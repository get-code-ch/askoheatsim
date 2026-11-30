# ASKOHEAT+ 2.0 : variables du package Home Assistant. Fichier fixe, identique au générateur du simulateur
# askoheatsim ; les valeurs sont dans askoheat.auto.tfvars (exportable et réimportable dans le générateur).

# --- Pilotage
variable "askoheat_link" {
  description = "Connexion de HA à l'appareil : modbus (hub Modbus TCP dans le package) ou integration (Askoheat+ de HACS)"
  type        = string
  validation {
    condition     = contains(["modbus", "integration"], var.askoheat_link)
    error_message = "modbus ou integration."
  }
}

variable "askoheat_mode" {
  description = "Voie de pilotage : feedin (registre 320), setpoint (319), step (318) ou analog (0-10 V par un module)"
  type        = string
  validation {
    condition     = contains(["feedin", "setpoint", "step", "analog"], var.askoheat_mode)
    error_message = "feedin, setpoint, step ou analog."
  }
}

variable "askoheat_target_simulator" {
  description = "true = simulateur (en consigne, sa charge est ajoutée à la mesure du compteur), false = appareil réel"
  type        = bool
}

# --- Connexion
variable "askoheat_host" {
  description = "Adresse (IP ou nom) de l'ASKOHEAT+ réel (connexion modbus)"
  type        = string
}

variable "askoheat_simulator_host" {
  description = "Adresse du simulateur (connexion modbus, askoheat_target_simulator = true)"
  type        = string
}

variable "askoheat_port" {
  description = "Port Modbus TCP"
  type        = number
  validation {
    condition     = var.askoheat_port >= 1 && var.askoheat_port <= 65535
    error_message = "Entre 1 et 65535."
  }
}

variable "askoheat_entity_prefix" {
  description = "Préfixe des entités de l'intégration Askoheat+ (connexion integration)"
  type        = string
  validation {
    condition     = can(regex("^[a-z0-9_]+$", var.askoheat_entity_prefix))
    error_message = "Minuscules, chiffres et _ uniquement."
  }
}

# --- Mesure au compteur
variable "askoheat_meter" {
  description = "two = deux capteurs (soutirage et injection), one = un capteur signé (+ soutirage, − injection)"
  type        = string
  validation {
    condition     = contains(["one", "two"], var.askoheat_meter)
    error_message = "one ou two."
  }
}

variable "askoheat_meter_unit" {
  description = "Unité des capteurs du compteur"
  type        = string
  validation {
    condition     = contains(["W", "kW"], var.askoheat_meter_unit)
    error_message = "W ou kW."
  }
}

variable "askoheat_grid_import_entity" {
  description = "Capteur de puissance soutirée au réseau (askoheat_meter = two)"
  type        = string
  validation {
    condition     = can(regex("^sensor\\.[a-z0-9_]+$", var.askoheat_grid_import_entity))
    error_message = "Une entité sensor.xxx."
  }
}

variable "askoheat_grid_export_entity" {
  description = "Capteur de puissance injectée au réseau (askoheat_meter = two)"
  type        = string
  validation {
    condition     = can(regex("^sensor\\.[a-z0-9_]+$", var.askoheat_grid_export_entity))
    error_message = "Une entité sensor.xxx."
  }
}

variable "askoheat_grid_entity" {
  description = "Capteur de puissance réseau signé (askoheat_meter = one)"
  type        = string
  validation {
    condition     = can(regex("^sensor\\.[a-z0-9_]+$", var.askoheat_grid_entity))
    error_message = "Une entité sensor.xxx."
  }
}

# --- Régulation
variable "askoheat_write_interval" {
  description = "Écriture de la commande toutes les N secondes (rester bien sous les 60 s du watchdog)"
  type        = number
  validation {
    condition     = var.askoheat_write_interval >= 1 && var.askoheat_write_interval <= 300
    error_message = "Entre 1 et 300 s."
  }
}

variable "askoheat_reserve" {
  description = "Réserve d'injection (W) : valeur de départ de input_number.askoheat_consigne_reserve, ou tampon de l'Auto feed-in"
  type        = number
  validation {
    condition     = var.askoheat_reserve >= 0 && var.askoheat_reserve <= 2000
    error_message = "Entre 0 et 2000 W."
  }
}

variable "askoheat_minimum" {
  description = "Puissance minimale pour chauffer (W, multiple de 500) : valeur de départ de input_number.askoheat_consigne_minimum"
  type        = number
  validation {
    condition     = var.askoheat_minimum >= 500 && var.askoheat_minimum % 500 == 0
    error_message = "Un multiple de 500 W, au moins 500."
  }
}

variable "askoheat_heater_max_power" {
  description = "Puissance nominale du corps de chauffe (W, 7 étages de 500 W)"
  type        = number
  validation {
    condition     = var.askoheat_heater_max_power >= 500 && var.askoheat_heater_max_power <= 30000
    error_message = "Entre 500 et 30000 W."
  }
}

variable "askoheat_light_entity" {
  description = "Entité du module 0-10 V (askoheat_mode = analog)"
  type        = string
  validation {
    condition     = can(regex("^light\\.[a-z0-9_]+$", var.askoheat_light_entity))
    error_message = "Une entité light.xxx."
  }
}

# --- Configuration de l'appareil (écrite au démarrage de HA en connexion modbus, à régler dans l'intégration sinon)
variable "askoheat_write_config" {
  description = "Écrire les registres 502, 503, 504 et 595 au démarrage de HA (connexion modbus)"
  type        = bool
}

variable "askoheat_watchdog" {
  description = "504 bit 0 : arrêt après 60 s sans écriture Modbus"
  type        = bool
}

variable "askoheat_auto_restart" {
  description = "504 bit 1 : reprise automatique après une coupure de la liaison"
  type        = bool
}

variable "askoheat_heatpump_input" {
  description = "502 bit 6 : contact PAC autorisé"
  type        = bool
}

variable "askoheat_emergency_input" {
  description = "502 bit 7 : bouton secours autorisé"
  type        = bool
}

variable "askoheat_min_temp_enabled" {
  description = "502 bit 9 : maintenir une température minimale (aussi sur le réseau)"
  type        = bool
}

variable "askoheat_min_temp" {
  description = "Température minimale maintenue (°C, registre 595)"
  type        = number
  validation {
    condition     = var.askoheat_min_temp >= 0 && var.askoheat_min_temp <= 95
    error_message = "Le registre 595 accepte 0 à 95 °C."
  }
}

variable "askoheat_auto_off_minutes" {
  description = "Arrêt après N minutes de chauffe continue (registre 503)"
  type        = number
  validation {
    condition     = var.askoheat_auto_off_minutes >= 2 && var.askoheat_auto_off_minutes <= 10080
    error_message = "Le registre 503 accepte 2 à 10080 minutes."
  }
}
