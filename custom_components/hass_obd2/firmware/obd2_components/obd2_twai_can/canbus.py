"""``canbus: - platform: obd2_twai_can``."""

from esphome import pins
import esphome.codegen as cg
from esphome.components import canbus
from esphome.components.canbus import CONF_BIT_RATE, CanbusComponent, CanSpeed
from esphome.components.esp32 import include_builtin_idf_component
import esphome.config_validation as cv
from esphome.const import (
    CONF_ID,
    CONF_MODE,
    CONF_RX_PIN,
    CONF_RX_QUEUE_LEN,
    CONF_TX_PIN,
    CONF_TX_QUEUE_LEN,
)

DEPENDENCIES = ["esp32"]

ns = cg.esphome_ns.namespace("obd2_twai_can")
Obd2TwaiCan = ns.class_("Obd2TwaiCan", CanbusComponent)
CanMode = ns.enum("CanMode")
CAN_MODES = {
    "NORMAL": CanMode.CAN_MODE_NORMAL,
    "LISTENONLY": CanMode.CAN_MODE_LISTEN_ONLY,
}

SUPPORTED_SPEEDS = CanSpeed.options(
    "50KBPS",
    "100KBPS",
    "125KBPS",
    "250KBPS",
    "500KBPS",
    "800KBPS",
    "1000KBPS",
    prefix="CAN_",
)

CONFIG_SCHEMA = canbus.CANBUS_SCHEMA.extend(
    {
        cv.GenerateID(): cv.declare_id(Obd2TwaiCan),
        cv.Optional(CONF_BIT_RATE, default="500KBPS"): cv.enum(
            SUPPORTED_SPEEDS, upper=True
        ),
        cv.Required(CONF_RX_PIN): pins.internal_gpio_input_pin_number,
        cv.Required(CONF_TX_PIN): pins.internal_gpio_output_pin_number,
        cv.Optional(CONF_MODE, default="NORMAL"): cv.enum(CAN_MODES, upper=True),
        cv.Optional(CONF_RX_QUEUE_LEN, default=64): cv.int_range(min=8, max=512),
        cv.Optional(CONF_TX_QUEUE_LEN, default=8): cv.int_range(min=1, max=64),
    }
)


async def to_code(config):
    include_builtin_idf_component("esp_driver_twai")
    var = cg.new_Pvariable(config[CONF_ID])
    await canbus.register_canbus(var, config, reports_status=True)
    cg.add(var.set_rx(config[CONF_RX_PIN]))
    cg.add(var.set_tx(config[CONF_TX_PIN]))
    cg.add(var.set_mode(config[CONF_MODE]))
    cg.add(var.set_rx_queue_len(config[CONF_RX_QUEUE_LEN]))
    cg.add(var.set_tx_queue_len(config[CONF_TX_QUEUE_LEN]))
