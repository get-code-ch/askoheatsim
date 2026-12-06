"""
Météo réelle pour le simulateur ASKOHEAT+ : mesures au pas de 10 minutes des stations
SwissMetNet de MeteoSuisse (données ouvertes, sans clé, https://opendata.swiss).

- Liste des stations qui mesurent le rayonnement global (gre000z0) ;
- par station : rayonnement global, diffus (ods000z0) et température (tre200s0) depuis 2020,
  gardés en mémoire dans des tableaux compacts (≈ 4 Mo), indexés par pas de 10 min UTC ;
- lookup(dt) : valeurs à l'instant simulé ; sans mesure (futur, temps accéléré, panne),
  même date et heure d'une année précédente (« rejeu ») ; avant 2020 : None.

Les téléchargements sont synchrones : les appeler hors de la boucle asyncio (asyncio.to_thread).
Bibliothèque standard uniquement.
"""

import csv
import io
import json
import logging
import math
import os
import re
import threading
import time
import urllib.parse
import urllib.request
from array import array
from datetime import datetime, timedelta, timezone

log = logging.getLogger("askoheatsim.meteo")

BASE = "https://data.geo.admin.ch/ch.meteoschweiz.ogd-smn"
SEARCH = "https://api3.geo.admin.ch/rest/services/api/SearchServer"
EPOCH = datetime(2020, 1, 1, tzinfo=timezone.utc)   # début du fichier historique 2020-2029
STEP_S = 600
PARAMS = ("gre000z0", "ods000z0", "tre200s0")       # global, diffus (W/m²), température à 2 m (°C)
UA = "askoheatsim (simulateur ASKOHEAT+)"
NOW_REFRESH_S = 600                                 # fichier du jour : publié toutes les 10 min
RECENT_REFRESH_S = 6 * 3600                         # fichier de l'année : mis à jour une fois par jour
MAX_REPLAY_YEARS = 8
NAN = float("nan")


def _get(url: str, timeout: float = 60) -> urllib.request.addinfourl:
    return urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": UA}), timeout=timeout)


def _text_lines(url: str):
    """Lignes d'un CSV MeteoSuisse (Latin-1), lues au fil du téléchargement (pas tout en mémoire)."""
    with _get(url, timeout=120) as r:
        yield from io.TextIOWrapper(r, encoding="latin-1", newline="")


def distance_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 6371 * 2 * math.asin(math.sqrt(a))


def _shift_years(dt: datetime, years: int) -> datetime:
    try:
        return dt.replace(year=dt.year - years)
    except ValueError:                                  # 29 février
        return dt.replace(year=dt.year - years, day=28)


def search_places(q: str, limit: int = 8) -> list[dict]:
    """Localités et NPA (geo.admin.ch) : [{label, lat, lon}]."""
    url = SEARCH + "?" + urllib.parse.urlencode({
        "searchText": q, "type": "locations", "origins": "zipcode,gg25", "sr": 4326, "limit": limit})
    with _get(url, timeout=10) as r:
        data = json.load(r)
    out = []
    for res in data.get("results", []):
        a = res.get("attrs", {})
        if "lat" in a and "lon" in a:
            label = re.sub(r"<[^>]+>", "", a.get("label", "")).strip()
            out.append({"label": label, "lat": round(float(a["lat"]), 5), "lon": round(float(a["lon"]), 5)})
    return out


class Meteo:
    def __init__(self, cache_dir: str | None = None):
        self.cache_dir = cache_dir
        self.stations: list[dict] = []          # stations qui mesurent le rayonnement (actives)
        self.abbr: str | None = None            # station chargée (ou en cours de chargement)
        self.data = {k: array("f") for k in PARAMS}
        self.status = "inactive"                # inactive / chargement / ok / erreur
        self.error = ""
        self.last_index = -1                    # dernier pas de 10 min avec une mesure
        self.next_now = 0.0                     # prochains rafraîchissements (temps réel)
        self.next_recent = 0.0
        self.lock = threading.Lock()
        self.busy = False

    # ------------------------------------------------------------ stations
    def load_stations(self):
        cache = self._cache_path("stations.json")
        if cache and os.path.exists(cache) and time.time() - os.path.getmtime(cache) < 30 * 86400:
            with open(cache, encoding="utf-8") as f:
                self.stations = json.load(f)
            return
        active = set()
        for row in csv.DictReader(_text_lines(BASE + "/ogd-smn_meta_datainventory.csv"), delimiter=";"):
            if row.get("parameter_shortname") == "gre000z0" and not (row.get("data_till") or "").strip():
                active.add(row["station_abbr"])
        stations = []
        for row in csv.DictReader(_text_lines(BASE + "/ogd-smn_meta_stations.csv"), delimiter=";"):
            if row.get("station_abbr") in active:
                try:
                    stations.append({"abbr": row["station_abbr"], "name": row["station_name"],
                                     "canton": row["station_canton"],
                                     "lat": float(row["station_coordinates_wgs84_lat"]),
                                     "lon": float(row["station_coordinates_wgs84_lon"]),
                                     "alt": round(float(row["station_height_masl"] or 0))})
                except (KeyError, ValueError):
                    continue
        if not stations:
            raise RuntimeError("liste des stations vide")
        self.stations = sorted(stations, key=lambda s: s["name"])
        if cache:
            with open(cache, "w", encoding="utf-8") as f:
                json.dump(self.stations, f, ensure_ascii=False)

    def nearest(self, lat: float, lon: float) -> tuple[dict, float]:
        if not self.stations:
            self.load_stations()
        best = min(self.stations, key=lambda s: distance_km(lat, lon, s["lat"], s["lon"]))
        return best, distance_km(lat, lon, best["lat"], best["lon"])

    def station(self, abbr: str | None) -> dict | None:
        return next((s for s in self.stations if s["abbr"] == abbr), None)

    # ------------------------------------------------------------ mesures
    def _cache_path(self, name: str) -> str | None:
        if not self.cache_dir:
            return None
        try:
            os.makedirs(self.cache_dir, exist_ok=True)
        except OSError:
            return None
        return os.path.join(self.cache_dir, name)

    def _file(self, abbr: str, kind: str) -> str:
        a = abbr.lower()
        return f"{BASE}/{a}/ogd-smn_{a}_t_{kind}.csv"

    def _parse_into(self, data: dict, url: str) -> int:
        """Ajoute les lignes d'un CSV dans data ; renvoie le dernier index rempli."""
        last = -1
        rows = _text_lines(url)
        header = next(rows).rstrip("\r\n").split(";")
        cols = {p: header.index(p) for p in PARAMS if p in header}
        its = header.index("reference_timestamp")
        for line in rows:
            f = line.rstrip("\r\n").split(";")
            if len(f) <= its:
                continue
            ts = f[its]
            try:   # dd.mm.YYYY HH:MM, UTC
                dt = datetime(int(ts[6:10]), int(ts[3:5]), int(ts[0:2]), int(ts[11:13]), int(ts[14:16]),
                              tzinfo=timezone.utc)
            except ValueError:
                continue
            i = int((dt - EPOCH).total_seconds()) // STEP_S
            if i < 0:
                continue
            got = False
            for p, c in cols.items():
                arr = data[p]
                if len(arr) <= i:
                    arr.extend(array("f", [NAN]) * (i + 1 - len(arr)))
                v = f[c] if c < len(f) else ""
                if v not in ("", "-"):
                    try:
                        arr[i] = float(v)
                        got = got or p == "gre000z0"
                    except ValueError:
                        pass
            if got:
                last = max(last, i)
        return last

    def load_station(self, abbr: str):
        """Charge (ou recharge) toutes les mesures d'une station. Bloquant : quelques secondes."""
        with self.lock:
            if self.busy:
                return
            self.busy = True
        try:
            self.abbr, self.status, self.error = abbr, "chargement", ""
            data = {k: array("f") for k in PARAMS}
            year0 = datetime(datetime.now(timezone.utc).year, 1, 1, tzinfo=timezone.utc)
            i_year = int((year0 - EPOCH).total_seconds()) // STEP_S
            # Années passées : fichier historique (≈ 44 Mo), gardé en cache sous forme compacte
            cache = self._cache_path(f"{abbr.lower()}-historical.bin")
            hist_ok = False
            if cache and os.path.exists(cache):
                try:
                    with open(cache, "rb") as fh:
                        meta = json.loads(fh.readline())
                        if meta.get("until", 0) >= i_year - 1:
                            for p in PARAMS:
                                data[p].frombytes(fh.read(meta["n"] * data[p].itemsize))
                            hist_ok = all(len(data[p]) == meta["n"] for p in PARAMS)
                except (OSError, ValueError, KeyError):
                    hist_ok = False
                if not hist_ok:
                    data = {k: array("f") for k in PARAMS}
            if not hist_ok and year0.year > EPOCH.year:
                until = self._parse_into(data, self._file(abbr, "historical_2020-2029"))
                n = min(len(data["gre000z0"]), i_year)
                for p in PARAMS:                       # l'année en cours vient de t_recent
                    del data[p][n:]
                    if len(data[p]) < n:
                        data[p].extend(array("f", [NAN]) * (n - len(data[p])))
                if cache and until >= 0:
                    self._purge_cache(keep=os.path.basename(cache))
                    with open(cache + ".tmp", "wb") as fh:
                        fh.write((json.dumps({"n": n, "until": min(until, n - 1)}) + "\n").encode())
                        for p in PARAMS:
                            fh.write(data[p].tobytes())
                    os.replace(cache + ".tmp", cache)
            self._parse_into(data, self._file(abbr, "recent"))
            self._parse_into(data, self._file(abbr, "now"))
            n = max(len(a) for a in data.values())
            for a in data.values():
                if len(a) < n:
                    a.extend(array("f", [NAN]) * (n - len(a)))
            self.data = data
            self.last_index = self._last_valid()
            now = time.time()
            self.next_now, self.next_recent = now + NOW_REFRESH_S, now + RECENT_REFRESH_S
            self.status = "ok"
            log.info("Météo : station %s chargée, dernière mesure %s", abbr, self.index_time(self.last_index))
        except Exception as e:                          # réseau, format… : le simulateur continue sans
            self.status, self.error = "erreur", str(e)[:200]
            self.next_now = time.time() + 300           # nouvel essai dans 5 min
            log.warning("Météo : chargement de %s impossible : %s", abbr, e)
        finally:
            self.busy = False

    def refresh(self):
        """Mesures du jour (toutes les 10 min) et de l'année (quelques fois par jour). Bloquant."""
        if self.busy or not self.abbr:
            return
        now = time.time()
        if self.status != "ok":
            if now >= self.next_now:
                self.load_station(self.abbr)
            return
        kinds = (["recent"] if now >= self.next_recent else []) + (["now"] if now >= self.next_now else [])
        if not kinds:
            return
        self.busy = True
        try:
            data = {k: array("f", a) for k, a in self.data.items()}   # copie : lookup() continue pendant ce temps
            for kind in kinds:
                self._parse_into(data, self._file(self.abbr, kind))
            n = max(len(a) for a in data.values())
            for a in data.values():
                if len(a) < n:
                    a.extend(array("f", [NAN]) * (n - len(a)))
            self.data = data
            self.last_index = self._last_valid()
            if "recent" in kinds:
                self.next_recent = now + RECENT_REFRESH_S
            self.next_now = now + NOW_REFRESH_S
        except Exception as e:
            log.warning("Météo : rafraîchissement impossible : %s", e)
            self.next_now = now + 120
        finally:
            self.busy = False

    def due(self) -> bool:
        if not self.abbr or self.busy:
            return False
        now = time.time()
        return now >= self.next_now or (self.status == "ok" and now >= self.next_recent)

    def _purge_cache(self, keep: str):
        try:
            for name in os.listdir(self.cache_dir):
                if name.endswith("-historical.bin") and name != keep:
                    os.remove(os.path.join(self.cache_dir, name))
        except OSError:
            pass

    def _last_valid(self) -> int:
        g = self.data["gre000z0"]
        for i in range(len(g) - 1, -1, -1):
            if not math.isnan(g[i]):
                return i
        return -1

    @staticmethod
    def index_time(i: int) -> datetime:
        return EPOCH + timedelta(seconds=i * STEP_S)

    # ------------------------------------------------------------ lecture
    def _interp(self, dt: datetime) -> dict | None:
        """Valeurs à l'instant dt (UTC). Chaque mesure est la moyenne des 10 min qui précèdent
        son horodatage : on la place au milieu de l'intervalle."""
        x = ((dt - EPOCH).total_seconds() + STEP_S / 2) / STEP_S
        i0 = math.floor(x)
        w = x - i0
        data = self.data
        g = data["gre000z0"]
        if i0 < 0 or i0 + 1 >= len(g):
            return None
        out = {}
        for p in PARAMS:
            a, b = data[p][i0], data[p][i0 + 1]
            if math.isnan(a) and math.isnan(b):
                if p == "gre000z0":
                    return None
                out[p] = None
                continue
            out[p] = b if math.isnan(a) else a if math.isnan(b) else a + (b - a) * w
        return out

    def lookup(self, dt: datetime) -> dict | None:
        """{ghi, dhi, temp, source (datetime UTC de la mesure), replay (années)} ou None."""
        if self.status != "ok":
            return None
        dt = dt.astimezone(timezone.utc)
        for years in range(MAX_REPLAY_YEARS + 1):
            d = _shift_years(dt, years) if years else dt
            if d < EPOCH:
                return None
            v = self._interp(d)
            if v is not None:
                return {"ghi": max(0.0, v["gre000z0"]), "dhi": v["ods000z0"], "temp": v["tre200s0"],
                        "source": d, "replay": years}
        return None
