#!/usr/bin/env python3
"""
Simulateur ASKOHEAT+ 2.0 (vendu par Domotec sous la référence DWP EHF 3.5 PV F 2.0)

- Serveur Modbus TCP imitant la table de registres publiée par Askoma
  (http://www.download.askoma.com/askofamily_plus/modbus/askoheat-modbus.html, v1.16)
- Modèle thermique simple d'un chauffe-eau à deux couches (haut / bas)
- Profil de ménage (household.py) : puisages, consommation de la maison, production PV
  (modèle synthétique ou mesures MeteoSuisse de la station la plus proche, meteo.py)
- Interface web (http://<hôte>:8080/) et API JSON (/api/state, /api/control, /api/frames, /api/grid,
  /api/history : 14 jours simulés au quart d'heure + bilans journaliers)

Uniquement la bibliothèque standard Python (>= 3.10). Aucune dépendance.

Variables d'environnement :
  MODBUS_PORT   port Modbus TCP          (défaut 5020 ; mettre 502 si root)
  HTTP_PORT     port de l'interface web  (défaut 8080)
  TANK_LITERS   volume du chauffe-eau    (défaut 300)
  START_TEMP    température initiale °C  (défaut 45)
  INPUT_SETTING registre 502, entrées autorisées (défaut 0x2FC : injection, consigne, étage,
                0-10 V, contact PAC, secours + température minimale)
  MIN_TEMP      registre 595, température minimale maintenue (défaut 45 °C)
  AUTO_OFF      registre 504, arrêt automatique  (défaut 0b01 : arrêt après 60 s sans écriture)
  COMPENSATE    mode au démarrage (défaut true) :
                true  = mode piloté : HA envoie la mesure du vrai compteur (320 / 202), le simulateur
                        y ajoute sa propre charge ; le port Modbus est ouvert
                false = mode autonome : le port Modbus est fermé, rien n'est échangé avec HA ;
                        le simulateur calcule la mesure au compteur et un gestionnaire d'énergie
                        simulé l'écrit par Modbus (319 consigne ou 320 injection), comme le package HA
  TZ_NAME       fuseau de l'horloge simulée (défaut Europe/Zurich)
  Météo réelle (option du ménage) : mesures MeteoSuisse téléchargées depuis data.geo.admin.ch (meteo.py),
                mises en cache dans <dossier de STATE_FILE>/meteo/ ; sans accès Internet : modèle synthétique.
  STATE_FILE    fichier JSON où l'état est sauvegardé (toutes les 10 s et à l'arrêt) et relu au
                démarrage : configuration 500-599, mode, profil du ménage, températures, compteurs.
                Absent = pas de persistance. Les variables ci-dessus ne servent alors qu'au premier
                démarrage et à la remise aux réglages d'usine (bouton ou registre 211).
"""

import asyncio
import json
import logging
import math
import os
import signal
import struct
import sys
import time
import urllib.parse
from collections import deque
from datetime import datetime, timezone, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))     # household.py, à côté de ce fichier
from household import Household, tank_flow  # noqa: E402
import meteo  # noqa: E402
from registers import config_defaults, f32_from, param_block, str_words, u32_words  # noqa: E402

log = logging.getLogger("askoheatsim")

MODBUS_PORT = int(os.environ.get("MODBUS_PORT", "5020"))
HTTP_PORT = int(os.environ.get("HTTP_PORT", "8080"))
TANK_LITERS = float(os.environ.get("TANK_LITERS", "300"))
START_TEMP = float(os.environ.get("START_TEMP", "45"))
# Configuration fixée au déploiement. Accepte le décimal, 0b… ou 0x…
INPUT_SETTING = int(os.environ.get("INPUT_SETTING", "0x2FC"), 0) & 0xFFFF
MIN_TEMP = int(os.environ.get("MIN_TEMP", "45"))
AUTO_OFF = int(os.environ.get("AUTO_OFF", "0b01"), 0) & 0xFF
COMPENSATE = os.environ.get("COMPENSATE", "true").strip().lower() in ("1", "true", "yes", "oui", "on")
try:
    from zoneinfo import ZoneInfo
    TZ = ZoneInfo(os.environ.get("TZ_NAME", "Europe/Zurich"))
except Exception:                       # pas de base de fuseaux : UTC+1 fixe
    TZ = timezone(timedelta(hours=1))

# 3 résistances, pondération binaire -> 7 étages réguliers de 500 W (3.5 kW)
HEATER_W = (500, 1000, 2000)
STEP_W = 500
MAX_STEP = 7
MAX_CLIENTS = 8                 # le vrai appareil accepte 8 connexions
WATCHDOG_S = 60                 # registres 200-202 effacés après 60 s
THERMOSTAT_HYST = 3.0           # °C
SUBSTEP_S = 10.0                # pas de calcul maximal en temps simulé
EMS_SRC = "gestionnaire simulé"  # client Modbus interne du mode autonome
EMS_INTERVAL_S = 10.0           # cadence d'écriture du gestionnaire simulé (temps simulé, comme le package HA)
EMS_MODES = ("setpoint", "feedin")
# Lectures du gestionnaire simulé : celles du package HA en Modbus YAML (terraform/packages/askoheat.yaml.tftpl),
# en temps réel comme HA : (fonction, adresse, nombre de registres, période en s, voie concernée ou None)
EMS_POLLS = ((4, 325, 2, 10, None), (4, 327, 2, 10, None), (4, 317, 1, 5, None), (4, 316, 1, 5, None),
             (4, 319, 1, 10, "setpoint"), (4, 320, 1, 10, "feedin"), (4, 626, 1, 10, None),
             (3, 502, 1, 300, None), (3, 595, 1, 300, None))
HIST_BUCKET_S = 900             # historique multi-jours : un point par quart d'heure simulé
HIST_DAYS = 14                  # jours conservés (historique et bilans journaliers)
HIST_KEYS = ("up", "low", "heater", "pv", "house", "imp", "exp", "tap")

# Registres de commande / configuration (écriture autorisée)
REG_STEP, REG_SETPOINT, REG_FEEDIN = 200, 201, 202
REG_EM_STEP, REG_EM_SETPOINT, REG_EM_FEEDIN = 318, 319, 320
REG_INPUT_SETTING, REG_AUTO_OFF_MIN, REG_AUTO_OFF, REG_LEGIO = 502, 503, 504, 510
REG_MIN_TEMP = 595
FEEDIN_REGS = (REG_FEEDIN, REG_EM_FEEDIN)
WRITABLE = {REG_STEP, REG_SETPOINT, REG_FEEDIN, REG_EM_STEP, REG_EM_SETPOINT,
            REG_EM_FEEDIN, REG_INPUT_SETTING, REG_AUTO_OFF_MIN, REG_AUTO_OFF, REG_LEGIO, REG_MIN_TEMP}
REG_SPACE = 1000
STATE_FILE = os.environ.get("STATE_FILE") or None
REG_FACTORY_RESET = 211
SERIAL = os.environ.get("SERIAL", "ASKOHEAT-SIM-0001")[:31]   # registres 0-15, 300-315, 400-415 (char[32])
WRITABLE |= set(range(500, 600)) | {REG_FACTORY_RESET}          # bloc de configuration, remise à zéro
SERIAL_WORDS = str_words(SERIAL, 16)
# Durées et compteurs par entrée (registres 647-664 et 679-696), dans l'ordre de la doc
SOURCES = ("step", "setpoint", "feedin", "hp", "analog", "emergency", "legio", "lowtariff", "mintemp")

# Bits du registre 502 (doc Askoma) : octet bas = entrées, octet haut bit 1 = température minimale
IN_FEEDIN, IN_SETPOINT, IN_STEP, IN_ANALOG, IN_HP, IN_EMERG = 2, 3, 4, 5, 6, 7
IN_MIN_TEMP = 9
MIN_TEMP_HYST = 3.0

FC_NAMES = {3: "lecture holding", 4: "lecture input", 6: "écriture", 16: "écriture multiple"}
EXC_NAMES = {1: "fonction non supportée", 2: "adresse invalide", 3: "valeur invalide"}


def s16(v: int) -> int:
    """uint16 -> int16"""
    v &= 0xFFFF
    return v - 0x10000 if v & 0x8000 else v


def u16(v: int) -> int:
    """int -> uint16 (complément à deux)"""
    return int(v) & 0xFFFF


def f32_words(x: float) -> tuple[int, int]:
    """float32 big-endian, mot de poids fort en premier (ABCD)"""
    hi, lo = struct.unpack(">HH", struct.pack(">f", float(x)))
    return hi, lo


class Simulator:
    def __init__(self):
        # Commandes (registres 200-202)
        self.cmd_step = 0
        self.cmd_setpoint = 0
        self.cmd_feedin = 0
        self.feedin_active = False       # 202 écrit depuis le dernier effacement
        self.last_cmd_write = None       # temps réel (monotonic)
        self.ha_feedin = None            # dernière valeur 202 reçue de HA (même ignorée)
        # Configuration
        self.input_setting = INPUT_SETTING
        self.auto_off = AUTO_OFF         # 504 : bit0 arrêt après 60 s, bit1 redémarrage
        self.auto_off_min = 1440         # 503 (minutes, 2-10080)
        self.legio_temp = 60             # 510
        self.min_temp = MIN_TEMP         # 595
        # Bloc de configuration 500-599 (502, 503, 504, 510 et 595 sont gérés à part ci-dessus)
        self.conf = config_defaults(TANK_LITERS, 3)
        self.params = param_block(SERIAL)
        self.limit_cut = False           # limite de température de l'entrée active (596-599, seuils 0-10 V)
        self.limit = None
        # Bloc de données 600-697 : durées en minutes, compteurs
        self.st = {"op": 0.0, "heater": [0.0] * 3, "relay": [0] * 4, "src_min": {k: 0.0 for k in SOURCES},
                   "src_cnt": {k: 0 for k in SOURCES}, "step_min": [0.0] * 7, "max_temp": 0.0, "legio_since": 0.0}
        self.prev_relays = [False] * 3
        self.prev_source = None
        self.min_heating = False
        self.thermostat_max = 65.0       # thermostat interne (réglage mécanique)
        # Entrées physiques simulées
        self.emergency_until = None      # temps simulé
        self.hp_request = False
        self.analog_v = 0.0              # entrée 0-10 V
        self.compensate = COMPENSATE
        # Modèle thermique
        self.tank_l = TANK_LITERS
        self.t_low = START_TEMP          # sonde 0, dans la bride (bas)
        self.t_up = START_TEMP + 3       # sonde 1, doigt de gant haut (option)
        self.t_cold = 10.0
        self.t_amb = 20.0
        self.manual_lpm = 0.0            # puisage manuel, à 40 °C au robinet
        self.speed = 1.0
        # Ménage
        self.house = Household(TZ)
        self.tap_lpm = 0.0
        self.tank_lpm = 0.0
        self.cold_tap = False
        self.draw_labels: list[str] = []
        self.house_w = 0.0
        self.house_labels: list[str] = []
        self.pv_w = 0.0
        self.grid_w = 0.0
        # État
        self.sim_time = 0.0
        self.step = 0
        self.mode = "arrêt"
        self.source = None               # entrée qui pilote (pour le registre 626)
        self.thermostat_cut = False
        self.on_since = None             # temps simulé
        self.auto_off_active = False
        self.energy_wh = 0.0
        self.days: dict[str, dict] = {}  # bilans journaliers
        self.clients: dict[str, dict] = {}
        self.aliases: dict[str, str] = {}
        self.events = deque(maxlen=80)
        self.history = deque(maxlen=600)
        # Historique multi-jours (temps simulé) : moyennes par quart d'heure, voir account()
        self.series = deque(maxlen=HIST_DAYS * 86400 // HIST_BUCKET_S)
        self.bucket = None               # quart d'heure en cours : {"k": index, "dt": s, sommes…}
        self.frames = deque(maxlen=2000) # trace Modbus
        self.frame_seq = 0
        self.frames_cleared = 0          # dernière séquence effacée (purge partagée par tous les navigateurs)
        # Gestionnaire d'énergie simulé (mode autonome) : écrit 319 ou 320 par Modbus, comme le package HA
        self.ems_mode = "setpoint"
        self.ems_reserve = 100
        self.ems_minimum = 500
        self.ems_next = 0.0              # temps simulé de la prochaine écriture
        self.ems_trace_t = 0.0           # temps réel de la dernière trame affichée
        self.ems_hidden = 0              # écritures non affichées depuis (vitesse accélérée)
        self.ems_last = None             # dernière écriture {"addr", "value"}
        self.ems_tid = 0
        self.ems_poll_next: dict[int, float] = {}   # adresse -> prochaine lecture (temps réel, monotonic)
        self.started = time.time()
        self.event("Simulateur démarré")

    # ------------------------------------------------------------------ utils
    def event(self, msg: str, src: str = "sim"):
        self.events.appendleft({"t": time.strftime("%H:%M:%S"), "src": src, "msg": msg})
        log.info("[%s] %s", src, msg)

    def alias(self, ip: str) -> str:
        """Nom stable d'un client sans exposer son IP (l'interface est publique)."""
        if ip not in self.aliases:
            self.aliases[ip] = "client " + chr(ord("A") + len(self.aliases) % 26)
        return self.aliases[ip]

    def trace(self, entry: dict):
        self.frame_seq += 1
        entry["seq"] = self.frame_seq
        entry["t"] = time.strftime("%H:%M:%S") + f".{int(time.time() * 1000) % 1000:03d}"
        self.frames.append(entry)

    @property
    def load_w(self) -> int:
        return self.step * STEP_W

    def relays(self) -> list[bool]:
        return [bool(self.step & (1 << i)) for i in range(3)]

    def emergency(self) -> bool:
        return self.emergency_until is not None and self.sim_time < self.emergency_until

    def enabled(self, bit: int) -> bool:
        return bool(self.input_setting & (1 << bit))

    def analog_threshold(self) -> int | None:
        """Seuil 0-10 V atteint (0-7), d'après les registres 556-589 (tension, étage, limite)."""
        best = None
        for k in range(8):
            if self.analog_v + 1e-6 >= f32_from(self.conf, 558 + 4 * k):
                best = k
        return best

    def analog_step(self) -> int:
        k = self.analog_threshold()
        return 0 if k is None else max(0, min(MAX_STEP, self.conf[560 + 4 * k] & 0xFF))

    @property
    def hp_power_w(self) -> int:
        return (self.conf[591] & 0xFF) * STEP_W

    def temp_limit(self, source: str | None) -> int | None:
        """Limite de température de l'entrée qui pilote (°C, sur la sonde de régulation)."""
        if source == "step":
            return self.conf[596] & 0xFF
        if source in ("setpoint", "feedin"):
            return self.conf[597] & 0xFF
        if source in ("hp", "emergency"):
            return self.conf[599] & 0xFF
        if source == "mintemp":
            return self.min_temp
        if source == "analog":
            k = self.analog_threshold()
            return None if k is None else self.conf[561 + 4 * k] & 0xFF
        return None

    def clear_commands(self, why: str):
        self.cmd_step = self.cmd_setpoint = 0
        if self.compensate:
            self.cmd_feedin = 0
            self.feedin_active = False
        self.last_cmd_write = None
        self.event(f"Registres 200-202 effacés ({why})")

    # ------------------------------------------------- gestionnaire simulé
    def ems_value(self) -> tuple[int, int]:
        """(registre, valeur) que le package HA écrirait avec la mesure simulée."""
        if self.ems_mode == "feedin":
            return REG_EM_FEEDIN, max(-30000, min(30000, round(self.grid_w)))
        # askoheat.yaml.tftpl, « Askoheat consigne calculée » : charge actuelle − mesure − réserve,
        # bornée à la puissance maximale ; sous le minimum : 0 ; écriture max(consigne, 250)
        target = min(max(self.load_w - self.grid_w - self.ems_reserve, 0), MAX_STEP * STEP_W)
        value = int(target) if target >= self.ems_minimum else 0
        return REG_EM_SETPOINT, max(value, 250)

    def ems_tick(self):
        """Une écriture FC6 du gestionnaire simulé, par le même chemin qu'un client Modbus TCP."""
        addr, value = self.ems_value()
        self.ems_last = {"addr": addr, "value": value}
        now = time.monotonic()
        if now - self.ems_trace_t < 1.0:     # vitesse accélérée : une écriture affichée par seconde réelle
            handle_pdu(struct.pack(">BHH", 6, addr, u16(value)), EMS_SRC)
            self.ems_hidden += 1
            return
        extra = ""
        if self.ems_hidden:
            extra = f"+{self.ems_hidden} écriture{'s' if self.ems_hidden > 1 else ''} non affichée" \
                    f"{'s' if self.ems_hidden > 1 else ''} (vitesse ×{self.speed:g})"
        self.ems_trace_t, self.ems_hidden = now, 0
        self.ems_frame(struct.pack(">BHH", 6, addr, u16(value)), extra)

    def ems_poll(self):
        """Lectures périodiques (temps réel), comme les capteurs Modbus du package HA."""
        now = time.monotonic()
        for fc, addr, count, period, mode in EMS_POLLS:
            if mode is not None and mode != self.ems_mode:
                continue
            if now >= self.ems_poll_next.get(addr, 0.0):
                self.ems_poll_next[addr] = now + period
                self.ems_frame(struct.pack(">BHH", fc, addr, count))

    def ems_frame(self, pdu: bytes, extra: str = ""):
        """Une transaction du gestionnaire simulé, par le même chemin qu'un client Modbus TCP, tracée."""
        resp, note = handle_pdu(pdu, EMS_SRC)
        if extra:
            note = f"{note}; {extra}" if note else extra
        # Trame complète (en-tête MBAP compris), comme si le gestionnaire passait par le port TCP
        self.ems_tid = (self.ems_tid + 1) & 0xFFFF
        req = struct.pack(">HHHB", self.ems_tid, 0, len(pdu) + 1, 1) + pdu
        out = struct.pack(">HHHB", self.ems_tid, 0, len(resp) + 1, 1) + resp
        entry = describe(pdu, resp)
        entry.update(client=EMS_SRC, tid=self.ems_tid, unit=1, req=req.hex(), resp=out.hex(), note=note)
        self.trace(entry)

    def set_ems(self, d: dict):
        changed = []
        if d.get("mode") in EMS_MODES and d["mode"] != self.ems_mode:
            self.ems_mode = d["mode"]
            # on repart de zéro : l'ancienne commande ne doit pas rester active
            self.cmd_setpoint = self.cmd_feedin = 0
            self.feedin_active = False
            changed.append("voie " + ("consigne 319" if self.ems_mode == "setpoint" else "injection 320"))
        if "reserve" in d:
            self.ems_reserve = max(0, min(3500, int(d["reserve"])))
            changed.append(f"réserve {self.ems_reserve} W")
        if "minimum" in d:
            self.ems_minimum = max(0, min(3500, int(d["minimum"])))
            changed.append(f"minimum {self.ems_minimum} W")
        if changed:
            self.ems_next = self.sim_time         # écriture immédiate
            self.event("Gestionnaire simulé : " + ", ".join(changed), "web")

    def clear_frames(self):
        self.frames.clear()
        self.frames_cleared = self.frame_seq
        self.ems_hidden = 0
        self.event("Trace Modbus effacée", "web")

    # --------------------------------------------------------------- pilotage
    def decide_step(self) -> tuple[int, str, str | None]:
        # Priorités : hypothèse (la doc n'en donne pas) — secours > PAC > 0-10 V > 200 > 201 > 202
        if self.emergency() and self.enabled(IN_EMERG):
            return min(MAX_STEP, self.conf[592] & 0xFF), "secours (étage du reg. 592)", "emergency"
        if self.enabled(IN_HP) and self.hp_request:
            return min(MAX_STEP, self.conf[591] & 0xFF), "contact PAC fermé (étage du reg. 591)", "hp"
        if self.enabled(IN_HP) and self.conf[590] & 0xFF:
            return min(MAX_STEP, self.conf[590] & 0xFF), "contact PAC ouvert (étage du reg. 590)", "hp"
        if self.enabled(IN_ANALOG) and self.analog_v >= 0.5:
            return self.analog_step(), f"entrée 0-10 V ({self.analog_v:.1f} V)", "analog"
        if self.enabled(IN_STEP) and self.cmd_step & 0x7:
            return self.cmd_step & 0x7, "étage imposé (reg. 200)", "step"
        if self.enabled(IN_SETPOINT) and self.cmd_setpoint >= 250:
            sp = max(0, min(self.cmd_setpoint, MAX_STEP * STEP_W))
            # Consigne sous le premier étage (HA écrit 250 W pour « arrêt ») : la température
            # minimale reste maintenue, comme en mode injection sans surplus
            if sp // STEP_W or not self.enabled(IN_MIN_TEMP):
                return sp // STEP_W, "consigne de puissance (reg. 201)", "setpoint"
        if self.enabled(IN_FEEDIN) and self.feedin_active:
            # Valeur d'injection : négatif = on injecte sur le réseau, positif = arrêt.
            # Case cochée : la mesure (vrai compteur) ne voit pas le corps de chauffe
            # simulé, on ajoute donc sa charge. Case décochée : la mesure est simulée
            # et contient déjà la charge.
            eff = self.cmd_feedin + (self.load_w if self.compensate else 0)
            available = self.load_w - eff
            src = EMS_SRC if not self.compensate else "HA"
            step = max(0, min(MAX_STEP, math.floor(available / STEP_W)))
            if step or not self.enabled(IN_MIN_TEMP):
                return step, f"injection (reg. 320/202, {src})", "feedin"
        # Maintien d'une température minimale (sonde de la bride), en dernier recours
        if self.enabled(IN_MIN_TEMP):
            if self.t_low < self.min_temp - (self.conf[593] & 0xFF or MIN_TEMP_HYST):
                self.min_heating = True
            elif self.t_low >= self.min_temp:
                self.min_heating = False
            if self.min_heating:
                return MAX_STEP, f"température minimale {self.min_temp} °C (reg. 595)", "mintemp"
        if self.enabled(IN_SETPOINT) and self.cmd_setpoint >= 250:
            return 0, "consigne de puissance (reg. 201) : sous le premier étage", "setpoint"
        if self.enabled(IN_FEEDIN) and self.feedin_active:
            return 0, "injection : pas de surplus", "feedin"
        return 0, "arrêt", None

    def tick(self, dt_real: float):
        # Watchdog Modbus (temps réel, comme l'appareil)
        if (self.auto_off & 1 and self.last_cmd_write is not None
                and time.monotonic() - self.last_cmd_write > WATCHDOG_S):
            self.clear_commands("watchdog : 60 s sans écriture")

        dt_total = dt_real * self.speed
        n = max(1, math.ceil(dt_total / SUBSTEP_S))
        for _ in range(n):
            self.substep(dt_total / n)

    def substep(self, dt: float):
        self.sim_time += dt
        now = self.house.now(self.sim_time)

        if self.emergency_until is not None and not self.emergency():
            self.emergency_until = None
            self.event("Fin du mode secours")

        # Ménage : puisages, maison, PV
        self.tap_lpm, self.draw_labels = self.house.tap_lpm(now)
        self.tap_lpm += self.manual_lpm
        if self.manual_lpm:
            self.draw_labels = self.draw_labels + ["puisage manuel"]
        self.house_w, self.house_labels = self.house.house_w(now)
        self.pv_w = self.house.pv_w(now)

        # Mode autonome : la mesure au compteur est simulée ; le gestionnaire simulé la transmet
        # par Modbus (319 ou 320), comme le ferait HA
        if not self.compensate:
            self.grid_w = self.house_w + self.load_w - self.pv_w
            if self.sim_time >= self.ems_next:
                self.ems_next = self.sim_time + EMS_INTERVAL_S
                self.ems_tick()

        step, mode, source = self.decide_step()

        # Thermostat interne sur la sonde de la bride
        if self.thermostat_cut and self.t_low < self.thermostat_max - THERMOSTAT_HYST:
            self.thermostat_cut = False
            self.event("Thermostat : réenclenchement")
        if not self.thermostat_cut and self.t_low >= self.thermostat_max:
            self.thermostat_cut = True
            self.event(f"Thermostat : coupure à {self.thermostat_max:.0f} °C")
        if self.thermostat_cut and step:
            step, mode = 0, mode + " — coupé par le thermostat"

        # Limite de température de l'entrée active (registres 596-599, seuils 0-10 V), hystérésis 593
        self.limit = self.temp_limit(source)
        if self.limit is None:
            self.limit_cut = False
        elif self.limit_cut and self.t_low < self.limit - (self.conf[593] & 0xFF):
            self.limit_cut = False
        elif not self.limit_cut and self.t_low >= self.limit:
            self.limit_cut = True
        if self.limit_cut and step:
            step, mode = 0, mode + f" — limite {self.limit} °C atteinte"

        # Arrêt automatique après N minutes de chauffe continue (reg. 503)
        if step and self.on_since is None:
            self.on_since = self.sim_time
        elif not step:
            self.on_since = None
            self.auto_off_active = False
        if self.on_since is not None and self.sim_time - self.on_since >= self.auto_off_min * 60 \
                and not self.emergency():
            self.clear_commands(f"{self.auto_off_min} min de chauffe continue (reg. 503)")
            self.on_since = None
            self.auto_off_active = True
            step, mode = 0, "arrêt (limite de chauffe continue)"

        if step != self.step and self.speed <= 60:
            self.event(f"Étage {self.step} → {step} ({step * STEP_W} W) — {mode}")
        self.step, self.mode, self.source = step, mode, source
        if self.compensate:
            # mesure « vue » par un vrai compteur, pour information
            self.grid_w = self.house_w + self.load_w - self.pv_w

        self.thermal(dt)
        self.account(now, dt)
        self.count(dt)

    def count(self, dt: float):
        """Bloc 600-697 : durées de fonctionnement et compteurs."""
        st, m = self.st, dt / 60
        st["op"] += m
        relays = self.relays()
        for i, on in enumerate(relays):
            if on:
                st["heater"][i] += m
            if on and not self.prev_relays[i]:
                st["relay"][i] += 1
        self.prev_relays = relays
        if self.step and self.source in st["src_min"]:
            st["src_min"][self.source] += m
            if self.source != self.prev_source:
                st["src_cnt"][self.source] += 1
        self.prev_source = self.source if self.step else None
        if self.step:
            st["step_min"][self.step - 1] += m
        st["max_temp"] = max(st["max_temp"], self.t_low, self.t_up)
        st["legio_since"] += m

    def thermal(self, dt: float):
        c = 4186.0
        m = self.tank_l / 2.0                       # kg par couche
        p = self.load_w
        self.t_low += p * dt / (m * c)
        self.energy_wh += p * dt / 3600.0
        # Convection : l'eau chaude du bas monte vite ; sinon conduction lente
        k = 0.02 if self.t_low > self.t_up else 0.0002
        d = (self.t_low - self.t_up) * min(1.0, k * dt) / 2.0
        self.t_low -= d
        self.t_up += d
        # Soutirage : l'eau chaude sort en haut, l'eau froide entre en bas.
        # Le robinet mélange à 40 °C : on ne prend au chauffe-eau que la part chaude.
        self.tank_lpm, self.cold_tap = tank_flow(self.tap_lpm, self.t_up, self.t_cold)
        if self.tank_lpm > 0:
            frac = min(1.0, self.tank_lpm / 60.0 * dt / m)
            self.t_up += frac * (self.t_low - self.t_up)
            self.t_low += frac * (self.t_cold - self.t_low)
        # Pertes statiques (~1.5 kWh/24 h à 60 °C pour 300 L)
        ua = 1.6 * self.tank_l / 300.0 / 2.0         # W/K par couche
        self.t_low -= ua * (self.t_low - self.t_amb) * dt / (m * c)
        self.t_up -= ua * (self.t_up - self.t_amb) * dt / (m * c)

    def account(self, now, dt: float):
        key = now.date().isoformat()
        d = self.days.get(key)
        if d is None:
            d = self.days[key] = {"date": key, "tap_l": 0.0, "tank_l": 0.0, "heater_kwh": 0.0,
                                  "pv_kwh": 0.0, "house_kwh": 0.0, "heater_pv_kwh": 0.0,
                                  "import_kwh": 0.0, "export_kwh": 0.0, "cold_min": 0.0}
            for old in sorted(self.days)[:-HIST_DAYS]:
                del self.days[old]
        h = dt / 3600
        d["tap_l"] += self.tap_lpm * dt / 60
        d["tank_l"] += self.tank_lpm * dt / 60
        d["heater_kwh"] += self.load_w * h / 1000
        d["pv_kwh"] += self.pv_w * h / 1000
        d["house_kwh"] += self.house_w * h / 1000
        # part du corps de chauffe couverte par le PV (après la maison)
        d["heater_pv_kwh"] += min(self.load_w, max(0.0, self.pv_w - self.house_w)) * h / 1000
        grid = self.house_w + self.load_w - self.pv_w
        d["import_kwh"] += max(0.0, grid) * h / 1000
        d["export_kwh"] += max(0.0, -grid) * h / 1000
        if self.cold_tap and self.tap_lpm > 0:
            d["cold_min"] += dt / 60
        self.sample(now, dt, grid)

    def sample(self, now, dt: float, grid: float):
        """Cumule le pas dans le quart d'heure en cours ; à chaque nouveau quart d'heure, le précédent
        devient un point de l'historique (moyennes : °C, W ; tap : litres puisés)."""
        k = int(now.timestamp() // HIST_BUCKET_S)
        b = self.bucket
        if b is not None and b["k"] != k:
            self.close_bucket()
            b = None
        if b is None:
            b = self.bucket = {"k": k, "dt": 0.0, **{key: 0.0 for key in HIST_KEYS}}
        b["dt"] += dt
        b["up"] += self.t_up * dt
        b["low"] += self.t_low * dt
        b["heater"] += self.load_w * dt
        b["pv"] += self.pv_w * dt
        b["house"] += self.house_w * dt
        b["imp"] += max(0.0, grid) * dt
        b["exp"] += max(0.0, -grid) * dt
        b["tap"] += self.tap_lpm * dt / 60

    def bucket_point(self, b: dict) -> dict:
        t = datetime.fromtimestamp(b["k"] * HIST_BUCKET_S, self.house.tz)
        n = b["dt"] or 1.0
        pt = {"t": t.strftime("%Y-%m-%dT%H:%M")}
        for key in HIST_KEYS:
            pt[key] = round(b[key], 1) if key == "tap" else round(b[key] / n, 2 if key in ("up", "low") else 0)
        return pt

    def close_bucket(self):
        b = self.bucket
        if b and b["dt"] > 0:
            self.series.append(self.bucket_point(b))
        self.bucket = None

    def clear_history(self):
        self.days.clear()
        self.history.clear()
        self.series.clear()
        self.bucket = None

    def history_api(self) -> dict:
        pts = list(self.series)
        if self.bucket and self.bucket["dt"] > 0:
            pts.append({**self.bucket_point(self.bucket), "partial": True})
        return {"bucket_min": HIST_BUCKET_S // 60, "keep_days": HIST_DAYS, "points": pts,
                "sim_now": self.house.now(self.sim_time).strftime("%Y-%m-%dT%H:%M"),
                "days": [{k: (round(v, 2) if isinstance(v, float) else v) for k, v in d.items()}
                         for _, d in sorted(self.days.items())]}

    def litres_40(self) -> float:
        """Eau mitigée à 40 °C disponible (approximation)."""
        m = self.tank_l / 2.0
        tot = 0.0
        for t in (self.t_up, self.t_low):
            if t > 40:
                tot += m * (t - self.t_cold) / (40 - self.t_cold)
        return tot

    # -------------------------------------------------------------- registres
    def status_flags(self) -> int:
        """Registres 109 / 624 (doc Askoma)."""
        r = self.relays()
        lo = (r[0] << 0) | (r[1] << 1) | (r[2] << 2)
        lo |= 1 << 4                                         # carte relais connectée (2.0)
        lo |= (self.step > 0) << 5                           # courant dans les résistances
        lo |= (self.hp_request and self.enabled(IN_HP)) << 6
        lo |= (self.emergency() and self.enabled(IN_EMERG)) << 7
        hi = (self.source == "analog") << 1
        hi |= (self.source == "setpoint") << 2
        hi |= (self.source == "feedin" and self.cmd_feedin < 0) << 3
        hi |= self.auto_off_active << 4
        hi |= (self.thermostat_cut or self.limit_cut) << 6
        return (hi << 8) | lo

    def control_input(self) -> int:
        """Registre 626 : entrée qui pilote (octet bas)."""
        bits = {"setpoint": 7, "feedin": 6, "emergency": 5, "hp": 4, "analog": 3, "step": 2, "mintemp": 0}
        return 1 << bits[self.source] if self.source in bits else 0

    def sensors(self) -> list[float | None]:
        """Sondes 0..4 ; None = non branchée."""
        return [self.t_low, self.t_up, None, None, None]

    # ------------------------------------------------------------ persistance
    PERSIST = ("input_setting", "auto_off", "auto_off_min", "legio_temp", "min_temp", "compensate",
               "thermostat_max", "t_cold", "speed", "manual_lpm", "analog_v", "hp_request",
               "t_low", "t_up", "energy_wh", "sim_time", "ems_mode", "ems_reserve", "ems_minimum")

    def snapshot(self) -> dict:
        d = {k: getattr(self, k) for k in self.PERSIST}
        d.update(version=1, saved=time.strftime("%Y-%m-%d %H:%M:%S"),
                 conf={str(a): v for a, v in self.conf.items()}, stats=self.st,
                 household=self.house.p, start=self.house.start.isoformat(), days=self.days,
                 series=list(self.series), bucket=self.bucket)
        return d

    def restore(self, d: dict):
        for k in self.PERSIST:
            if k in d:
                setattr(self, k, type(getattr(self, k))(d[k]))
        for a, v in d.get("conf", {}).items():
            if 500 <= int(a) <= 599:
                self.conf[int(a)] = int(v) & 0xFFFF
        st = d.get("stats", {})
        for k, v in st.items():
            if k in self.st and isinstance(v, type(self.st[k])):
                self.st[k] = v
        if isinstance(d.get("household"), dict):
            self.house.p.update({k: v for k, v in d["household"].items() if k in self.house.p})
        if d.get("start"):
            self.house.set_start(d["start"])
        if isinstance(d.get("days"), dict):
            self.days = d["days"]
        if isinstance(d.get("series"), list):
            self.series.extend(p for p in d["series"] if isinstance(p, dict) and "t" in p)
        if isinstance(d.get("bucket"), dict) and all(k in d["bucket"] for k in ("k", "dt", *HIST_KEYS)):
            self.bucket = d["bucket"]
        self.event(f"État restauré (sauvegarde du {d.get('saved', '?')})")

    def factory_reset(self, src: str):
        """Réglages d'usine : configuration de l'appareil seulement (pas le ménage ni l'eau)."""
        self.input_setting, self.auto_off = INPUT_SETTING, AUTO_OFF
        self.auto_off_min, self.legio_temp, self.min_temp = 1440, 60, MIN_TEMP
        self.conf = config_defaults(TANK_LITERS, 3)
        self.event("Réglages d'usine : configuration 500-599 remise aux valeurs par défaut", src)
        save_state()

    def read_reg(self, a: int) -> int:
        s = self.sensors()
        sv = [0.0 if v is None else v for v in s]
        if a in (100, 102, 104, 106):                # sondes 1-4, entier °C
            return u16(round(sv[(a - 100) // 2 + 1]))
        if a == 108 or a == 321:
            return 255 if self.emergency() else 0
        if 300 <= a <= 315 or 0 <= a <= 15:          # numéro de série, 2 caractères par mot
            return SERIAL_WORDS[a % 300]
        if 400 <= a <= 455:                          # bloc paramètres
            return self.params.get(a, 0)
        if a == 316:                                 # bloc EMA : état (= 624)
            return self.status_flags()
        if a == 317:                                 # bloc EMA : puissance (= 625)
            return self.load_w
        if a == 322:
            return 255 if self.hp_request else 0
        if a in (323, 324):
            return f32_words(self.analog_v)[a - 323]
        if a in (109, 624):
            return self.status_flags()
        if a in (110, 625):
            return self.load_w
        if a == 626:
            return self.control_input()
        if a in (REG_STEP, REG_EM_STEP):
            return self.cmd_step
        if a in (REG_SETPOINT, REG_EM_SETPOINT):
            return u16(self.cmd_setpoint)
        if a in FEEDIN_REGS:
            return u16(self.cmd_feedin)
        if 325 <= a <= 334:                          # bloc EMA : sondes 0..4 en float32
            return f32_words(sv[(a - 325) // 2])[(a - 325) % 2]
        if a == REG_INPUT_SETTING:
            return self.input_setting
        if a == REG_AUTO_OFF_MIN:
            return self.auto_off_min
        if a == REG_AUTO_OFF:
            return self.auto_off
        if a == REG_LEGIO:
            return self.legio_temp
        if a == REG_MIN_TEMP:
            return self.min_temp
        if 500 <= a <= 599:                          # reste du bloc de configuration
            return self.conf.get(a, 0)
        if 600 <= a <= 697 and a not in (624, 625, 626, 632) and not 634 <= a <= 639:
            return self.data_reg(a)
        if a == 631:
            return 0
        if a == 632:                                 # sondes présentes + limite atteinte
            # octet haut bit 0 : limite fixée par le maintien de la température minimale
            return (sum(1 << i for i, v in enumerate(s) if v is not None) | ((self.thermostat_cut or self.limit_cut) << 6)
                    | ((self.source == "mintemp") << 8))
        if 634 <= a <= 638:                          # sondes 4..0, entier
            return u16(round(sv[4 - (a - 634)]))
        if a == 639:
            return self.analog_step()
        if 706 <= a <= 715:                          # sondes 4..0, float32
            idx = 4 - (a - 706) // 2
            return f32_words(sv[idx])[(a - 706) % 2]
        if a in (716, 717):                          # tension entrée 0-10 V
            return f32_words(self.analog_v)[a - 716]
        return 0

    def data_reg(self, a: int) -> int:
        """Bloc de données 600-697 (hors registres d'état traités dans read_reg)."""
        st = self.st
        u32 = {600: st["op"], 602: st["heater"][0], 604: st["heater"][1], 606: st["heater"][2],
               612: st["relay"][0], 614: st["relay"][1], 616: st["relay"][2], 618: st["relay"][3],
               628: st["legio_since"], 645: 1}
        countdown = 0
        if self.on_since is not None:
            countdown = max(0.0, self.auto_off_min - (self.sim_time - self.on_since) / 60)
        u32[641] = countdown
        u32[643] = (self.emergency_until - self.sim_time) / 60 if self.emergency() else 0
        for i, k in enumerate(SOURCES):
            u32[647 + 2 * i] = st["src_min"][k]
            u32[679 + 2 * i] = st["src_cnt"][k]
        for i in range(7):
            u32[665 + 2 * i] = st["step_min"][i]
        if a in u32:
            return u32_words(int(u32[a]))[0]
        if a - 1 in u32:
            return u32_words(int(u32[a - 1]))[1]
        if a == 640:                                 # limite de température en vigueur
            return self.limit if self.limit is not None else round(self.thermostat_max)
        if a == 697:
            return round(st["max_temp"])
        return 0

    def write_reg(self, a: int, v: int, src: str) -> tuple[bool, str]:
        """Renvoie (accepté, remarque pour la trace)."""
        if a not in WRITABLE:
            return False, ""
        note = ""
        ev = (lambda *_: None) if src == EMS_SRC else self.event   # 1 écriture / 10 s : pas dans le journal
        if a in (REG_STEP, REG_EM_STEP):
            self.cmd_step = v & 0x7
            self.last_cmd_write = time.monotonic()
            ev(f"Écriture reg. {a} = {v & 0x7} (étage)", src)
        elif a in (REG_SETPOINT, REG_EM_SETPOINT):
            self.cmd_setpoint = s16(v)
            self.last_cmd_write = time.monotonic()
            ev(f"Écriture reg. {a} = {s16(v)} W (consigne)", src)
        elif a in FEEDIN_REGS:
            self.ha_feedin = s16(v)
            self.last_cmd_write = time.monotonic()
            if self.compensate or src == EMS_SRC:
                self.cmd_feedin = s16(v)
                self.feedin_active = True
                ev(f"Écriture reg. {a} = {s16(v)} W (injection)", src)
            else:
                note = "ignorée : mesure simulée (mode autonome)"
        elif a == REG_INPUT_SETTING:
            self.input_setting = v & 0xFFFF
            self.event(f"Écriture reg. 502 = {v:#011b} (entrées autorisées)", src)
        elif a == REG_AUTO_OFF_MIN:
            self.auto_off_min = max(2, min(10080, v))
            self.event(f"Écriture reg. 503 = {self.auto_off_min} min", src)
        elif a == REG_AUTO_OFF:
            self.auto_off = v & 0xFF
            self.event(f"Écriture reg. 504 = {v & 0xFF:#010b} (arrêt auto)", src)
        elif a == REG_LEGIO:
            self.legio_temp = max(50, min(65, v & 0xFF))
            self.event(f"Écriture reg. 510 = {self.legio_temp} °C", src)
        elif a == REG_MIN_TEMP:
            self.min_temp = max(0, min(95, v & 0xFF))
            self.event(f"Écriture reg. 595 = {self.min_temp} °C (température minimale)", src)
        elif a == REG_FACTORY_RESET:
            self.factory_reset(src)
        elif 500 <= a <= 599:
            self.conf[a] = v & 0xFFFF
            self.event(f"Écriture reg. {a} = {v & 0xFFFF} (configuration)", src)
        return True, note

    # ------------------------------------------------------------ interface
    def set_compensate(self, on: bool):
        """True = mode piloté par HA, False = mode autonome (port Modbus fermé)."""
        if on == self.compensate:
            return
        self.compensate = on
        # Les commandes de HA ne survivent pas à un changement de mode : on repart de zéro
        self.cmd_step = self.cmd_setpoint = self.cmd_feedin = 0
        self.feedin_active = False
        self.last_cmd_write = None
        self.ha_feedin = None
        self.ems_last = None
        self.ems_next = self.sim_time
        self.ems_poll_next.clear()
        if on:
            self.event("Mode piloté : port Modbus ouvert, la mesure d'injection vient de HA", "web")
        else:
            self.event("Mode autonome : port Modbus fermé, le gestionnaire simulé écrit par Modbus", "web")
        self.trace({"client": "simulateur", "kind": "web", "fc": None, "addr": None, "req": "", "resp": "",
                    "desc": "mode piloté : port Modbus ouvert" if on else "mode autonome : port Modbus fermé, connexions coupées ; le gestionnaire simulé prend la main",
                    "note": ""})
        try:
            asyncio.get_running_loop().create_task(modbus_open() if on else modbus_close())
        except RuntimeError:            # hors boucle asyncio (tests)
            pass

    def control(self, d: dict):
        if "draw_lpm" in d:
            self.manual_lpm = max(0.0, min(30.0, float(d["draw_lpm"])))
        if "t_cold" in d:
            self.t_cold = max(2.0, min(25.0, float(d["t_cold"])))
        if "speed" in d:
            self.speed = max(0.1, min(3600.0, float(d["speed"])))
        if "thermostat_max" in d:
            self.thermostat_max = max(40.0, min(85.0, float(d["thermostat_max"])))
        if "compensate" in d:
            self.set_compensate(bool(d["compensate"]))
        if d.get("mode") in ("pilote", "autonome"):
            self.set_compensate(d["mode"] == "pilote")
        if "hp_request" in d:
            self.hp_request = bool(d["hp_request"])
            self.event(f"Contact PAC {'fermé' if self.hp_request else 'ouvert'}", "web")
        if "hp_power_w" in d:
            self.conf[591] = max(0, min(MAX_STEP, int(d["hp_power_w"]) // STEP_W))
        if "analog_v" in d:
            self.analog_v = max(0.0, min(10.0, float(d["analog_v"])))
            self.event(f"Entrée 0-10 V : {self.analog_v:.1f} V", "web")
        if d.get("emergency") is True:
            self.emergency_until = self.sim_time + 24 * 3600
            self.event("Bouton secours : 100 % pendant 24 h", "web")
        if d.get("emergency") is False:
            self.emergency_until = None
            self.event("Mode secours annulé", "web")
        if "reset_temp" in d:
            t = max(5.0, min(85.0, float(d["reset_temp"])))
            self.t_low = self.t_up = t
            self.event(f"Températures réinitialisées à {t:.0f} °C", "web")
        if isinstance(d.get("meteo_place"), dict):
            pl = d["meteo_place"]
            lat, lon = float(pl["lat"]), float(pl["lon"])
            if not (45.5 <= lat <= 48.0 and 5.5 <= lon <= 10.7):
                raise ValueError("lieu hors de Suisse")
            meteo_bg(meteo_select, str(pl.get("label", ""))[:80], lat, lon)
            if self.house.p["weather"] != "réelle":
                self.house.update({"weather": "réelle"})
        if "household" in d and isinstance(d["household"], dict):
            changed = self.house.update(d["household"])
            if changed:
                self.event("Profil du ménage modifié : " + ", ".join(changed), "web")
        if d.get("factory_reset") is True:
            self.factory_reset("web")
        if isinstance(d.get("ems"), dict):
            self.set_ems(d["ems"])
        if d.get("clear_frames") is True:
            self.clear_frames()
        if "start" in d:
            self.house.set_start(str(d["start"]))
            self.sim_time = 0.0
            self.clear_history()
            self.event(f"Horloge simulée : départ le {self.house.start:%d.%m.%Y %H:%M}", "web")
        if "write" in d:
            # Depuis l'interface web : seulement les commandes 200-202.
            # La configuration (502, 504…) est fixée au déploiement.
            for a, v in d["write"].items():
                a = int(a)
                if a not in (REG_STEP, REG_SETPOINT, REG_FEEDIN):
                    self.event(f"Refus : reg. {a} non modifiable depuis l'interface", "web")
                    continue
                ok, note = self.write_reg(a, u16(int(v)), "web")
                shown = s16(u16(int(v)))
                self.trace({"client": "interface web", "kind": "web", "fc": 6, "addr": a,
                            "desc": f"écriture {a} = {shown}", "note": note, "req": "", "resp": ""})

    def state(self) -> dict:
        wd = None
        if self.auto_off & 1 and self.last_cmd_write is not None:
            wd = max(0.0, WATCHDOG_S - (time.monotonic() - self.last_cmd_write))
        regs = {a: self.read_reg(a) for a in
                (316, 317, 318, 319, 320, 321, 322, 502, 503, 504, 510, 595, 626, 632, 639)}
        now = self.house.now(self.sim_time)
        today = self.days.get(now.date().isoformat())
        return {
            "step": self.step, "load_w": self.load_w, "relays": self.relays(),
            "mode": self.mode, "thermostat_cut": self.thermostat_cut,
            "thermostat_max": self.thermostat_max,
            "t_low": round(self.t_low, 2), "t_up": round(self.t_up, 2),
            "t_cold": self.t_cold, "draw_lpm": self.manual_lpm, "speed": self.speed,
            "tap_lpm": round(self.tap_lpm, 1), "tank_lpm": round(self.tank_lpm, 1),
            "cold_tap": self.cold_tap, "draws": self.draw_labels,
            "house_w": round(self.house_w), "house_loads": self.house_labels,
            "pv_w": round(self.pv_w), "grid_w": round(self.grid_w),
            "tank_l": self.tank_l, "litres_40": round(self.litres_40()),
            "energy_kwh": round(self.energy_wh / 1000, 3),
            "cmd": {"step": self.cmd_step, "setpoint": self.cmd_setpoint,
                    "feedin": self.cmd_feedin, "feedin_active": self.feedin_active,
                    "ha_feedin": self.ha_feedin},
            "watchdog_s": None if wd is None else round(wd, 1),
            "input_setting": self.input_setting, "auto_off": self.auto_off,
            "auto_off_min": self.auto_off_min, "min_temp": self.min_temp,
            "emergency": self.emergency(),
            "emergency_left_h": round((self.emergency_until - self.sim_time) / 3600, 1)
            if self.emergency() else 0,
            "hp_request": self.hp_request, "hp_power_w": self.hp_power_w,
            "analog_v": self.analog_v, "analog_step": self.analog_step(),
            "persist": STATE_FILE is not None,
            "compensate": self.compensate, "run_mode": "pilote" if self.compensate else "autonome",
            "ems": {"mode": self.ems_mode, "reserve": self.ems_reserve, "minimum": self.ems_minimum,
                    "last": self.ems_last, "active": not self.compensate},
            "modbus_open": MODBUS_SERVER is not None,
            "clients": list(self.clients.values()),
            "sim_time_h": round(self.sim_time / 3600, 3),
            "sim_now": now.strftime("%Y-%m-%dT%H:%M"),
            "sim_start": self.house.start.strftime("%Y-%m-%dT%H:%M"),
            "household": self.house.state(),
            "meteo": meteo_state(),
            "schedule": self.house.schedule(now),
            "today": None if today is None else {k: (round(v, 2) if isinstance(v, float) else v)
                                                 for k, v in today.items()},
            "days": [{k: (round(v, 2) if isinstance(v, float) else v) for k, v in d.items()}
                     for _, d in sorted(self.days.items())],
            "registers": regs, "events": list(self.events),
            "history": list(self.history),
            "modbus_port": MODBUS_PORT,
        }


SIM = Simulator()
# Météo réelle (MeteoSuisse) : mesures en cache à côté de l'état persistant
METEO = meteo.Meteo(os.path.join(os.path.dirname(STATE_FILE), "meteo") if STATE_FILE else None)
SIM.house.meteo = METEO
DEFAULT_PLACE = {"label": "1530 Payerne", "lat": 46.8203, "lon": 6.9383}   # station de référence du Plateau


def save_state(why: str = ""):
    """Écrit l'état dans STATE_FILE (écriture atomique). Sans STATE_FILE : rien."""
    if not STATE_FILE:
        return
    try:
        tmp = STATE_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(SIM.snapshot(), f, ensure_ascii=False)
        os.replace(tmp, STATE_FILE)
        if why:
            log.info("État sauvegardé (%s)", why)
    except (OSError, TypeError, ValueError) as e:
        log.warning("Sauvegarde impossible dans %s : %s", STATE_FILE, e)


def load_state():
    if not STATE_FILE or not os.path.exists(STATE_FILE):
        return
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            SIM.restore(json.load(f))
    except (OSError, ValueError, TypeError) as e:
        log.warning("État illisible dans %s, démarrage avec les valeurs par défaut : %s", STATE_FILE, e)


load_state()


# ======================================================================== Météo
METEO_PENDING = False
PLACES_CACHE: dict[str, list] = {}


def meteo_bg(fn, *args):
    """Exécute un téléchargement météo dans un thread (jamais dans la boucle asyncio)."""
    global METEO_PENDING
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:                # hors boucle (tests)
        return
    METEO_PENDING = True

    def done(_):
        global METEO_PENDING
        METEO_PENDING = False
    loop.create_task(asyncio.to_thread(fn, *args)).add_done_callback(done)


def meteo_load(abbr: str):
    if not METEO.stations:
        try:
            METEO.load_stations()
        except Exception as e:
            log.warning("Météo : liste des stations indisponible : %s", e)
    METEO.load_station(abbr)


def meteo_select(label: str, lat: float, lon: float):
    """Lieu choisi : station la plus proche qui mesure le rayonnement, puis ses mesures."""
    try:
        st, km = METEO.nearest(lat, lon)
    except Exception as e:
        METEO.status, METEO.error = "erreur", f"liste des stations : {e}"[:200]
        SIM.event("Météo réelle : liste des stations MeteoSuisse indisponible", "web")
        return
    SIM.house.set_place(label, lat, lon, st["abbr"])
    SIM.event(f"Météo réelle : {label or 'lieu choisi'} → station {st['name']} ({st['abbr']}, {km:.0f} km)", "web")
    if METEO.abbr != st["abbr"] or METEO.status != "ok":
        METEO.load_station(st["abbr"])
    if METEO.status == "ok":
        SIM.event(f"Météo réelle : mesures de {st['name']} chargées", "sim")
    else:
        SIM.event(f"Météo réelle : mesures indisponibles ({METEO.error}), modèle synthétique en attendant", "sim")


def meteo_sync():
    """Appelé régulièrement : charge la station du profil, rafraîchit les mesures récentes."""
    if METEO_PENDING or SIM.house.p["weather"] != "réelle":
        return
    p = SIM.house.p
    if not p["meteo_station"]:
        meteo_bg(meteo_select, DEFAULT_PLACE["label"], DEFAULT_PLACE["lat"], DEFAULT_PLACE["lon"])
    elif METEO.abbr != p["meteo_station"]:
        METEO.abbr, METEO.status = p["meteo_station"], "chargement"
        meteo_bg(meteo_load, p["meteo_station"])
    elif METEO.due():
        meteo_bg(METEO.refresh)


def meteo_state() -> dict:
    p = SIM.house.p
    st = METEO.station(p["meteo_station"])
    info = SIM.house.meteo_info
    out = {"enabled": p["weather"] == "réelle", "place": p["meteo_place"], "status": METEO.status,
           "error": METEO.error, "station": None, "source": None, "replay": None, "ghi": None, "temp": None,
           "last": None}
    if st:
        out["station"] = dict(st, km=round(meteo.distance_km(p["meteo_lat"], p["meteo_lon"], st["lat"], st["lon"]), 1))
    if METEO.last_index >= 0 and METEO.status == "ok":
        out["last"] = METEO.index_time(METEO.last_index).astimezone(TZ).strftime("%Y-%m-%dT%H:%M")
    if info:
        out.update(source=info["source"].astimezone(TZ).strftime("%Y-%m-%dT%H:%M"), replay=info["replay"],
                   ghi=round(info["ghi"]), temp=None if info["temp"] is None else round(info["temp"], 1))
    return out


async def places(q: str) -> list:
    q = q.strip()[:60]
    if len(q) < 2:
        return []
    if q not in PLACES_CACHE:
        if len(PLACES_CACHE) > 300:
            PLACES_CACHE.clear()
        PLACES_CACHE[q] = await asyncio.to_thread(meteo.search_places, q)
    return PLACES_CACHE[q]


# ======================================================================= Modbus
def exc(fc: int, code: int) -> bytes:
    return bytes([fc | 0x80, code])


def handle_pdu(pdu: bytes, src: str) -> tuple[bytes, str]:
    """Traite une requête ; renvoie (réponse, remarque pour la trace)."""
    if not pdu:
        return exc(0, 1), ""
    fc = pdu[0]
    try:
        if fc in (3, 4):
            addr, count = struct.unpack(">HH", pdu[1:5])
            if not 1 <= count <= 125:
                return exc(fc, 3), ""
            if addr + count > REG_SPACE:
                return exc(fc, 2), ""
            vals = [SIM.read_reg(a) for a in range(addr, addr + count)]
            return bytes([fc, 2 * count]) + struct.pack(f">{count}H", *vals), ""
        if fc == 6:
            addr, val = struct.unpack(">HH", pdu[1:5])
            ok, note = SIM.write_reg(addr, val, src)
            if not ok:
                return exc(fc, 2), ""
            return pdu[:5], note
        if fc == 16:
            addr, count, bc = struct.unpack(">HHB", pdu[1:6])
            if not 1 <= count <= 123 or bc != 2 * count:
                return exc(fc, 3), ""
            if any(a not in WRITABLE for a in range(addr, addr + count)):
                return exc(fc, 2), ""
            vals = struct.unpack(f">{count}H", pdu[6:6 + bc])
            notes = []
            for i, v in enumerate(vals):
                _, note = SIM.write_reg(addr + i, v, src)
                if note:
                    notes.append(f"{addr + i} {note}")
            return bytes([16]) + struct.pack(">HH", addr, count), "; ".join(notes)
    except struct.error:
        return exc(fc, 3), ""
    return exc(fc, 1), ""


def describe(pdu: bytes, resp: bytes) -> dict:
    """Décodage lisible d'une transaction pour la trace."""
    out = {"fc": pdu[0] if pdu else None, "addr": None, "count": None, "values": None,
           "kind": "read", "desc": "", "exc": None}
    fc = out["fc"]
    try:
        if fc in (3, 4):
            addr, count = struct.unpack(">HH", pdu[1:5])
            out.update(addr=addr, count=count)
            if resp and not resp[0] & 0x80:
                out["values"] = list(struct.unpack(f">{count}H", resp[2:2 + 2 * count]))
            out["desc"] = f"{FC_NAMES[fc]} {addr}" + (f" ×{count}" if count > 1 else "")
        elif fc == 6:
            addr, val = struct.unpack(">HH", pdu[1:5])
            out.update(addr=addr, count=1, values=[val], kind="write")
            shown = s16(val) if addr in (201, 202, 319, 320) else val
            out["desc"] = f"écriture {addr} = {shown}"
        elif fc == 16:
            addr, count = struct.unpack(">HH", pdu[1:5])
            vals = list(struct.unpack(f">{count}H", pdu[6:6 + 2 * count]))
            out.update(addr=addr, count=count, values=vals, kind="write")
            out["desc"] = f"écriture multiple {addr}…{addr + count - 1} = {vals}"
        else:
            out["desc"] = f"fonction {fc}"
    except (struct.error, KeyError, TypeError):
        out["desc"] = "trame mal formée"
    if resp and resp[0] & 0x80:
        code = resp[1] if len(resp) > 1 else 0
        out["exc"] = code
        out["kind"] = "exc"
        out["desc"] += f" → exception {code} ({EXC_NAMES.get(code, '?')})"
    return out


MODBUS_SERVER: asyncio.base_events.Server | None = None
WRITERS: dict[str, asyncio.StreamWriter] = {}


async def modbus_open():
    """Mode piloté : écoute sur le port Modbus."""
    global MODBUS_SERVER
    if MODBUS_SERVER is None:
        MODBUS_SERVER = await asyncio.start_server(modbus_conn, "0.0.0.0", MODBUS_PORT)
        log.info("Port Modbus %d ouvert", MODBUS_PORT)


async def modbus_close():
    """Mode autonome : coupe les connexions et n'écoute plus (connexion refusée côté HA)."""
    global MODBUS_SERVER
    srv, MODBUS_SERVER = MODBUS_SERVER, None
    if srv is not None:
        srv.close()
    for w in list(WRITERS.values()):
        w.close()
    log.info("Port Modbus %d fermé", MODBUS_PORT)


async def modbus_conn(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
    peer = writer.get_extra_info("peername")
    ip = peer[0] if peer else "?"
    key = f"{SIM.alias(ip)}:{peer[1] if peer else '?'}"
    if not SIM.compensate:              # course entre la fermeture et une connexion entrante
        writer.close()
        return
    if len(SIM.clients) >= MAX_CLIENTS:
        SIM.event(f"Connexion refusée ({MAX_CLIENTS} clients max) : {key}", "modbus")
        writer.close()
        return
    SIM.clients[key] = {"peer": key, "since": time.strftime("%H:%M:%S"), "requests": 0}
    WRITERS[key] = writer
    SIM.event(f"Client connecté : {key}", "modbus")
    try:
        while True:
            hdr = await reader.readexactly(7)
            tid, pid, length, unit = struct.unpack(">HHHB", hdr)
            if pid != 0 or not 2 <= length <= 260:
                break
            pdu = await reader.readexactly(length - 1)
            SIM.clients[key]["requests"] += 1
            resp, note = handle_pdu(pdu, SIM.alias(ip))
            out = struct.pack(">HHHB", tid, 0, len(resp) + 1, unit) + resp
            writer.write(out)
            entry = describe(pdu, resp)
            entry.update(client=key, tid=tid, unit=unit, req=(hdr + pdu).hex(), resp=out.hex(), note=note)
            SIM.trace(entry)
            await writer.drain()
    except (asyncio.IncompleteReadError, ConnectionError):
        pass
    finally:
        SIM.clients.pop(key, None)
        WRITERS.pop(key, None)
        SIM.event(f"Client déconnecté : {key}", "modbus")
        writer.close()


# ========================================================================= HTTP
HERE = Path(__file__).parent
STATIC = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/favicon.svg": ("favicon.svg", "image/svg+xml"),
    "/favicon.ico": ("favicon.svg", "image/svg+xml"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/trace.js": ("trace.js", "text/javascript; charset=utf-8"),
    "/config.js": ("config.js", "text/javascript; charset=utf-8"),
    "/history.js": ("history.js", "text/javascript; charset=utf-8"),
    # Template et fichiers Terraform du package HA (générateur de l'onglet Configuration)
    "/terraform/askoheat.tf": ("terraform/askoheat.tf", "text/plain; charset=utf-8"),
    "/terraform/askoheat_variables.tf": ("terraform/askoheat_variables.tf", "text/plain; charset=utf-8"),
    "/terraform/packages/askoheat.yaml.tftpl": ("terraform/packages/askoheat.yaml.tftpl", "text/plain; charset=utf-8"),
}


def frames_after(seq: int) -> dict:
    if seq > SIM.frame_seq:          # le simulateur a redémarré
        seq = 0
    return {"last": SIM.frame_seq, "cleared": SIM.frames_cleared,
            "frames": [f for f in SIM.frames if f["seq"] > seq]}


async def http_conn(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
    try:
        line = await asyncio.wait_for(reader.readline(), 10)
        parts = line.decode("latin-1").split()
        if len(parts) < 2:
            return
        method, target = parts[0], parts[1]
        path, _, query = target.partition("?")
        params = dict(p.partition("=")[::2] for p in query.split("&") if p)
        headers = {}
        while True:
            h = await reader.readline()
            if h in (b"\r\n", b"\n", b""):
                break
            k, _, v = h.decode("latin-1").partition(":")
            headers[k.strip().lower()] = v.strip()
        n = min(int(headers.get("content-length", "0") or 0), 65536)
        body = await reader.readexactly(n) if n else b""

        status, ctype, out = "200 OK", "application/json", b""
        if method == "GET" and path in STATIC:
            name, ctype = STATIC[path]
            # dans le cluster, la ConfigMap monte tous les fichiers à plat dans /app
            f = HERE / name
            out = (f if f.exists() else HERE / Path(name).name).read_bytes()
        elif method == "GET" and path == "/api/state":
            out = json.dumps(SIM.state()).encode()
        elif method == "GET" and path == "/api/history":
            out = json.dumps(SIM.history_api()).encode()
        elif method == "GET" and path == "/api/frames":
            try:
                seq = int(params.get("after", "0"))
            except ValueError:
                seq = 0
            out = json.dumps(frames_after(seq)).encode()
        elif method == "GET" and path == "/api/places":
            try:
                out = json.dumps(await places(urllib.parse.unquote_plus(params.get("q", "")))).encode()
            except Exception as e:      # geo.admin.ch injoignable
                status, out = "502 Bad Gateway", json.dumps({"error": str(e)[:200]}).encode()
        elif method == "GET" and path == "/api/grid":
            out = json.dumps({"grid_w": round(SIM.grid_w), "pv_w": round(SIM.pv_w),
                              "house_w": round(SIM.house_w), "heater_w": SIM.load_w,
                              "simulated": not SIM.compensate}).encode()
        elif method == "POST" and path == "/api/control":
            try:
                SIM.control(json.loads(body or b"{}"))
                out = json.dumps(SIM.state()).encode()
            except (ValueError, TypeError, KeyError) as e:
                status, out = "400 Bad Request", json.dumps({"error": str(e)}).encode()
        elif path == "/healthz":
            ctype, out = "text/plain", b"ok"
        else:
            status, ctype, out = "404 Not Found", "text/plain", b"not found"
        writer.write(f"HTTP/1.1 {status}\r\nContent-Type: {ctype}\r\n"
                     f"Content-Length: {len(out)}\r\nCache-Control: no-store\r\n"
                     f"Connection: close\r\n\r\n".encode() + out)
        await writer.drain()
    except (asyncio.TimeoutError, asyncio.IncompleteReadError, ConnectionError):
        pass
    finally:
        writer.close()


# ======================================================================== Boucle
async def sim_loop():
    last = time.monotonic()
    n = 0
    while True:
        await asyncio.sleep(0.5)
        now = time.monotonic()
        SIM.tick(now - last)
        last = now
        if not SIM.compensate:
            SIM.ems_poll()
        n += 1
        if n % 20 == 0:                      # sauvegarde toutes les 10 s
            save_state()
            meteo_sync()
        if n % 2 == 0:                       # un point d'historique par seconde
            SIM.history.append({"t": round(SIM.sim_time / 3600, 4),
                                "up": round(SIM.t_up, 2), "low": round(SIM.t_low, 2),
                                "w": SIM.load_w, "pv": round(SIM.pv_w), "house": round(SIM.house_w),
                                "grid": round(SIM.grid_w), "tap": round(SIM.tap_lpm, 1)})


async def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    if SIM.compensate:
        await modbus_open()
    meteo_sync()
    web = await asyncio.start_server(http_conn, "0.0.0.0", HTTP_PORT)
    log.info("Mode %s, Modbus TCP sur le port %d (%s), interface web sur http://0.0.0.0:%d/",
             "piloté" if SIM.compensate else "autonome", MODBUS_PORT,
             "ouvert" if SIM.compensate else "fermé", HTTP_PORT)
    # Arrêt propre (SIGTERM de Kubernetes, Ctrl-C) : sauvegarde puis sortie avec le code 0
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    async with web:
        tasks = [asyncio.create_task(web.serve_forever()), asyncio.create_task(sim_loop())]
        await stop.wait()
        save_state("arrêt")
        await modbus_close()
        for t in tasks:
            t.cancel()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
