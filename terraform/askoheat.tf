# ASKOHEAT+ 2.0 : rendu du package Home Assistant (packages/askoheat.yaml.tftpl).
# Fichier fixe, identique au générateur du simulateur askoheatsim : les réglages sont dans askoheat.auto.tfvars.
#
# local.askoheat_package est le contenu de askoheat.yaml, à placer dans le dossier packages de HA
# (homeassistant: packages: !include_dir_named packages), par exemple dans une ConfigMap :
#   data = { "askoheat.yaml" = local.askoheat_package }

locals {
  askoheat_package = templatefile("${path.module}/packages/askoheat.yaml.tftpl", {
    link             = var.askoheat_link
    mode             = var.askoheat_mode
    target_simulator = var.askoheat_target_simulator
    host             = var.askoheat_target_simulator ? var.askoheat_simulator_host : var.askoheat_host
    port             = var.askoheat_port
    entity_prefix    = var.askoheat_entity_prefix
    # Mesure au compteur en W signée : capteur fourni tel quel, ou sensor.askoheat_reseau créé par le package
    meter              = var.askoheat_meter
    meter_unit         = var.askoheat_meter_unit
    grid_import_entity = var.askoheat_grid_import_entity
    grid_export_entity = var.askoheat_grid_export_entity
    grid_entity        = var.askoheat_grid_entity
    grid_sensor        = var.askoheat_meter == "one" && var.askoheat_meter_unit == "W" ? var.askoheat_grid_entity : "sensor.askoheat_reseau"
    # Puissance du corps de chauffe : capteur Modbus du package, ou celui de l'intégration
    load_sensor      = var.askoheat_link == "modbus" ? "sensor.askoheat_puissance" : "sensor.${var.askoheat_entity_prefix}_heater_load"
    write_interval   = var.askoheat_write_interval
    reserve          = var.askoheat_reserve
    minimum          = var.askoheat_minimum
    heater_max_power = var.askoheat_heater_max_power
    light_entity     = var.askoheat_light_entity
    write_config     = var.askoheat_write_config
    watchdog         = var.askoheat_watchdog
    auto_restart     = var.askoheat_auto_restart
    heatpump_input   = var.askoheat_heatpump_input
    emergency_input  = var.askoheat_emergency_input
    min_temp_enabled = var.askoheat_min_temp_enabled
    min_temp         = var.askoheat_min_temp
    auto_off_minutes = var.askoheat_auto_off_minutes
  })
}
