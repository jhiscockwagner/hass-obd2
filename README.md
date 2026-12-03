# hass OBD2

A Home Assistant integration (`hass_obd2`) that reads vehicle data over OBD2 through a custom ESP32-C5 CAN board running ESPHome. It identifies the vehicle (VIN, then the NHTSA vPIC decoder), finds the matching signal definitions in [OBDb](https://github.com/OBDb), lets you choose which signals you want, generates the ESPHome firmware configuration for the board, and exposes the chosen signals as sensors and binary sensors.

> **Status.** Everything that can be tested without a car is tested (see [Testing](#testing)). The firmware compiles and links for the ESP32-C5, but it has **never been run on the board or in a vehicle**. Treat the first connection to a car as an experiment, and read [docs/limitations.md](docs/limitations.md) first.

> **Before you ship or redistribute anything based on OBDb data**, contact the OBDb maintainers at support@clutch.engineering. See [docs/ATTRIBUTION.md](docs/ATTRIBUTION.md).

## How it works

```
 car ── OBD2 port ── ESP32-C5 board (ESPHome) ── Wi-Fi ── Home Assistant
        CAN 500k     polls, raw bytes only                  decodes with OBDb
```

1. You pick the ESPHome device. The integration connects to it with its own ESPHome API connection.
2. The VIN is read from the car (one-time probe firmware) or typed in. It is decoded once with NHTSA vPIC.
3. You confirm the decoded make, model and year. The integration proposes an OBDb repository and you can override it.
4. You select signals, grouped by category.
5. The integration writes an ESPHome YAML file plus two small external components. **You** build and flash them with ESPHome. The integration never compiles or flashes anything.
6. The board polls the car read-only and forwards the raw response bytes. Home Assistant decodes them with the OBDb definitions.

Details: [docs/architecture.md](docs/architecture.md). Design decisions: [../decisions.md](../decisions.md).

## Install

Copy `custom_components/hass_obd2` into your Home Assistant `custom_components` directory (or add this repository to HACS as a custom repository), restart, and add **hass OBD2** under *Settings → Devices & services*. Step by step: [docs/setup.md](docs/setup.md).

Requirements: Home Assistant 2026.12 or newer, ESPHome 2026.11 or newer, and the WeAct ESP32-C5 CAN board described in [docs/hardware.md](docs/hardware.md).

## Safety

The integration and the firmware are read-only. They never clear trouble codes, reset or code ECUs, run actuator tests, write data or change diagnostic sessions. The firmware allowlist is `01`, `21`, `22` (reads) and `09 02` (VIN, only in the one-time probe firmware); there is no API that sends anything else. Connecting any device to a vehicle bus carries risk, in particular a wrong CAN bit rate. See [docs/limitations.md](docs/limitations.md).

## Documentation

| Topic | Where |
| --- | --- |
| All 16 topics, with their locations | [docs/README.md](docs/README.md) |
| Hardware | [docs/hardware.md](docs/hardware.md) |
| Firmware: configuration, generation, build and flash | [docs/firmware.md](docs/firmware.md) |
| Installation and setup | [docs/setup.md](docs/setup.md) |
| VIN and NHTSA | [docs/vin.md](docs/vin.md) |
| OBDb: repository, signals, updates | [docs/obdb.md](docs/obdb.md) |
| Entities | [docs/entities.md](docs/entities.md) |
| Architecture | [docs/architecture.md](docs/architecture.md) |
| Troubleshooting | [docs/troubleshooting.md](docs/troubleshooting.md) |
| Supported vehicles and limitations | [docs/limitations.md](docs/limitations.md) |
| Licence and attribution | [docs/ATTRIBUTION.md](docs/ATTRIBUTION.md), [LICENSE-NOTICE](LICENSE-NOTICE) |

## Development and testing

```bash
uv venv --python 3.14 .venv
uv pip install --python .venv/bin/python -e ../core -e ../core/packages/pytest-homeassistant aioesphomeapi ruff
.venv/bin/python -m pytest tests            # unit, flow and entity tests, no network, no hardware
.venv/bin/ruff check custom_components tests
```

- `tests/test_obdb_decoder.py` replays 435 real OBDb test-case frames (Hyundai Elantra, Ford Mustang Mach-E) through the decoder.
- `tests/test_firmware.py::test_isotp_core_on_host` compiles the ISO-TP core with `g++` and runs `tests/firmware/isotp_core_test.cpp` (needs `g++`).
- `tests/test_firmware.py::test_generated_yaml_is_valid_esphome_config` runs `esphome config` on the generated files. ESPHome pins `aioesphomeapi` differently from Home Assistant, so install it in a separate environment and point `ESPHOME_BIN` at it: `uv venv /tmp/esphome-venv && uv pip install --python /tmp/esphome-venv/bin/python esphome && ESPHOME_BIN=/tmp/esphome-venv/bin/esphome .venv/bin/python -m pytest tests`.
- Full firmware compilation (`esphome compile`) was run by hand for both generated configurations; it is not part of the test suite because it downloads the ESP-IDF toolchain.
- `scripts/fetch_fixtures.py` refreshes the OBDb fixtures (`tests/fixtures/obdb`).
