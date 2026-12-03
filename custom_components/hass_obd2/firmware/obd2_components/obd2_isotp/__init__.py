"""ESPHome external component: read-only OBD-II / UDS polling over ISO-TP.

Generated configuration (see hass_obd2/firmware/generator.py) lists the commands.
The component only ever sends service 0x01, 0x21 and 0x22 reads (and the VIN read
09 02 when ``vin`` is configured); validation below refuses anything else at build
time and the C++ engine refuses it again at run time.
"""

import esphome.codegen as cg
from esphome.components import canbus, text_sensor
import esphome.config_validation as cv
from esphome.const import CONF_ID, CONF_INTERVAL, CONF_TIMEOUT

CODEOWNERS = ["@hass-obd2"]
DEPENDENCIES = ["canbus"]
AUTO_LOAD = ["text_sensor"]

obd2_ns = cg.esphome_ns.namespace("obd2_isotp")
Obd2IsoTp = obd2_ns.class_("Obd2IsoTp", cg.Component)

CONF_CANBUS_ID = "canbus_id"
CONF_COMMANDS = "commands"
CONF_TX_ID = "tx_id"
CONF_RX_ID = "rx_id"
CONF_EXTENDED_IDS = "extended_ids"
CONF_ADDRESS_BYTE = "address_byte"
CONF_SERVICE = "service"
CONF_PID = "pid"
CONF_STATUS = "status"
CONF_VIN = "vin"
CONF_VIN_TOKEN = "vin_token"
CONF_MIN_REQUEST_GAP = "min_request_gap"
CONF_BUS_IDLE_TIMEOUT = "bus_idle_timeout"
CONF_REQUIRE_BUS_ACTIVITY = "require_bus_activity"
CONF_PADDING_BYTE = "padding_byte"
CONF_FLOW_CONTROL_STMIN = "flow_control_stmin"

READ_SERVICES = {0x01: 1, 0x21: 1, 0x22: 2}


def _validate_command(config):
    service = config[CONF_SERVICE]
    pid = config[CONF_PID]
    if service not in READ_SERVICES:
        raise cv.Invalid(
            f"service 0x{service:02X} is not allowed: this component is read only "
            "(0x01, 0x21 and 0x22 only)"
        )
    if len(pid) != READ_SERVICES[service]:
        raise cv.Invalid(
            f"service 0x{service:02X} takes a {READ_SERVICES[service]} byte PID"
        )
    if service == 0x22 and pid == [0xF1, 0x90]:
        raise cv.Invalid("DID 0xF190 returns the VIN and is refused")
    max_id = 0x1FFFFFFF if config[CONF_EXTENDED_IDS] else 0x7FF
    for key in (CONF_TX_ID, CONF_RX_ID):
        if config[key] > max_id:
            raise cv.Invalid(f"{key} does not fit a CAN identifier of that length")
    return config


COMMAND_SCHEMA = cv.All(
    text_sensor.text_sensor_schema(text_sensor.TextSensor).extend(
        {
            cv.Required(CONF_TX_ID): cv.int_range(min=0, max=0x1FFFFFFF),
            cv.Required(CONF_RX_ID): cv.int_range(min=0, max=0x1FFFFFFF),
            cv.Optional(CONF_EXTENDED_IDS, default=False): cv.boolean,
            cv.Optional(CONF_ADDRESS_BYTE): cv.hex_uint8_t,
            cv.Required(CONF_SERVICE): cv.hex_uint8_t,
            cv.Required(CONF_PID): cv.ensure_list(cv.hex_uint8_t),
            cv.Required(CONF_INTERVAL): cv.All(
                cv.positive_time_period_milliseconds,
                cv.Range(min=cv.TimePeriod(milliseconds=100)),
            ),
            cv.Optional(CONF_TIMEOUT, default="300ms"): cv.All(
                cv.positive_time_period_milliseconds,
                cv.Range(
                    min=cv.TimePeriod(milliseconds=50),
                    max=cv.TimePeriod(milliseconds=5000),
                ),
            ),
        }
    ),
    _validate_command,
)

CONFIG_SCHEMA = cv.Schema(
    {
        cv.GenerateID(): cv.declare_id(Obd2IsoTp),
        cv.GenerateID(CONF_CANBUS_ID): cv.use_id(canbus.CanbusComponent),
        cv.Optional(CONF_STATUS): text_sensor.text_sensor_schema(
            text_sensor.TextSensor
        ),
        cv.Optional(CONF_VIN): text_sensor.text_sensor_schema(
            text_sensor.TextSensor
        ).extend({cv.Required(CONF_VIN_TOKEN): cv.int_range(min=1, max=0xFFFFFFFF)}),
        cv.Optional(CONF_COMMANDS, default=[]): cv.ensure_list(COMMAND_SCHEMA),
        cv.Optional(
            CONF_MIN_REQUEST_GAP, default="25ms"
        ): cv.positive_time_period_milliseconds,
        cv.Optional(
            CONF_BUS_IDLE_TIMEOUT, default="15s"
        ): cv.positive_time_period_milliseconds,
        cv.Optional(CONF_REQUIRE_BUS_ACTIVITY, default=True): cv.boolean,
        cv.Optional(CONF_PADDING_BYTE, default=0x00): cv.hex_uint8_t,
        cv.Optional(CONF_FLOW_CONTROL_STMIN, default=1): cv.int_range(min=0, max=127),
    }
).extend(cv.COMPONENT_SCHEMA)


async def to_code(config):
    var = cg.new_Pvariable(config[CONF_ID])
    await cg.register_component(var, config)
    bus = await cg.get_variable(config[CONF_CANBUS_ID])
    cg.add(var.set_canbus(bus))
    cg.add(
        var.set_engine_config(
            config[CONF_MIN_REQUEST_GAP].total_milliseconds,
            config[CONF_BUS_IDLE_TIMEOUT].total_milliseconds,
            config[CONF_REQUIRE_BUS_ACTIVITY],
            config[CONF_PADDING_BYTE],
            config[CONF_FLOW_CONTROL_STMIN],
        )
    )
    if CONF_STATUS in config:
        sensor = await text_sensor.new_text_sensor(config[CONF_STATUS])
        cg.add(var.set_status_sensor(sensor))
    if CONF_VIN in config:
        sensor = await text_sensor.new_text_sensor(config[CONF_VIN])
        cg.add(var.set_vin_sensor(sensor))
        cg.add(var.set_vin_token(config[CONF_VIN][CONF_VIN_TOKEN]))
    for command in config[CONF_COMMANDS]:
        sensor = await text_sensor.new_text_sensor(command)
        address_byte = command.get(CONF_ADDRESS_BYTE)
        cg.add(
            var.add_command(
                sensor,
                command[CONF_TX_ID],
                command[CONF_RX_ID],
                command[CONF_EXTENDED_IDS],
                address_byte is not None,
                address_byte or 0,
                command[CONF_SERVICE],
                command[CONF_PID],
                command[CONF_INTERVAL].total_milliseconds,
                command[CONF_TIMEOUT].total_milliseconds,
            )
        )
