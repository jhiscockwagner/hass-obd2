# hass OBD2: design decisions

Each entry records the context, the options considered, the choice and why it wins. Open assumptions are at the end. The architecture overview lives in `hass-obd2/docs/architecture.md`.

Sources of truth used: the WeAct ESP32-C5 CAN board README and schematic (hardware), `instructions.md` (requirements), the HA core checkout at 2026.12.0.dev0 (conventions), ESPHome 2026.11.2 source (firmware APIs), and live OBDb / NHTSA / GitHub responses (data formats).

---

## D1. Location and build

- **Context.** The workspace holds a Home Assistant core checkout, a cookiecutter template and the hardware folder. The instructions say to build in a `custom_components` directory.
- **Options.** (a) Put the integration inside `core/homeassistant/components`. (b) A sibling `hass-obd2/` repository with `custom_components/hass_obd2`. (c) The same sibling, tested with `pytest-homeassistant-custom-component`.
- **Choice.** (b), with its own uv virtualenv that installs `core` and `core/packages/pytest-homeassistant` editable. The user chose this.
- **Why.** Inside `core/` the integration would be held to core hassfest rules (quality scale, brands, requirements pinning) and would dirty a checkout the user wants kept clean. The PyPI test package pins to released HA, but this checkout is 2026.12.0.dev0 with the in-tree test plugin.
- **Deviation from the plan layout.** The firmware external component sources live in `custom_components/hass_obd2/firmware/obd2_components/obd2_isotp/`, not in a top-level `firmware/` folder. HACS installs only `custom_components/<domain>`, and the integration has to ship the component sources to the user, so one copy inside the integration is the single source of truth. The cookiecutter output was too small to be worth running (three files, no config flow), so the files were written by hand against the same layout (`hacs.json`, `custom_components/`, `tests/`).

## D2. Firmware/HA boundary

- **Context.** Section 2 of the instructions forbids implementing decoding twice.
- **Options.** (a) Decode on the ESP and publish final values. (b) Decode on both sides. (c) The firmware owns bus access only and publishes raw response payloads, and Home Assistant decodes.
- **Choice.** (c). The firmware does CAN, ISO-TP, scheduling and request safety, and emits the raw payload hex plus an uptime stamp. All decoding, scaling, units and enum mapping live in `obdb/decoder.py`.
- **Why.** OBDb data fixes land often. With (a) every fix means a reflash and a second decoder in C++. Decoding in Python is also testable against OBDb's own `test_cases` frames.

## D3. Transport

- **Context.** Values must reach HA, and the device is offline for long periods.
- **Options.** (a) Stock ESPHome entities. (b) `homeassistant.event` from the device. (c) MQTT. (d) The integration opens its own `aioesphomeapi` connection.
- **Choice.** (d), using `ReconnectLogic`, Noise PSK encryption, and a state subscription. One per-command `text_sensor` carries the payload, and each is `disabled_by_default` so the stock `esphome` integration does not create entities for them.
- **Why.** Stock entities cap states at 255 characters, would tie the integration to private unique-ID formats of another integration, and would scale entity count with command count. `homeassistant.event` is not buffered while HA is down, and MQTT needs a broker. A second API connection works because ESPHome allows several clients (default `max_connections` is 5; documented).

## D4. Offline buffering

- **Context.** "When the device reconnects it should report the most recent values."
- **Options.** (a) SNTP timestamps. (b) A flash ring buffer. (c) Keep the latest raw sample per command in RAM with an uptime stamp, and let ESPHome's initial state dump replay it on connect.
- **Choice.** (c). Each sample reads `<uptime_ms>:<hex payload>`. A status text sensor carries the current uptime (published every 5 s and on client connect), so HA computes `boot_time = receive_time - uptime` and the real sample time.
- **Why.** The car has no network, so SNTP is unavailable. A flash buffer adds wear and complexity for a use case that needs only the latest value. The error of the time estimate is bounded by the status publication interval.

## D5. Stale policy

- **Context.** Entities must not show misleading stale values as current.
- **Options.** (a) Always show the last value. (b) Always wait for a fresh poll. (c) Unavailable while disconnected, replay the last value on reconnect if it is recent enough.
- **Choice.** (c), chosen by the user. The replay limit is `max(10 x freq, 300 s)`, and a replayed value has a `sampled_at` attribute. While connected, a value older than the limit (the vehicle is off, so polling has stopped) also becomes unavailable.
- **Why.** It keeps useful offline values (for example a tyre pressure from the last drive) while still refusing to present a day-old engine RPM as live.

## D6. Firmware configuration delivery

- **Context.** The integration must not compile or flash (section 3), and must not overwrite unrelated ESPHome projects.
- **Options.** (a) Compile from HA. (b) Drive the ESPHome dashboard's private coordinator. (c) Generate files and let the user build them in ESPHome. (d) Push a runtime command table to the device.
- **Choice.** (c). The generator writes a dedicated `obd2-<slug>.yaml` plus the `obd2_components/` folder to `<config>/hass_obd2/<slug>/`. It never touches other YAML or `secrets.yaml`. It offers a zip download through a signed URL, and the YAML in a copy-paste text box. Build and flash stay in ESPHome.
- **Why.** (a) is forbidden by the instructions, (b) is a private API that breaks without notice, and (d) cannot work because the `text_sensor` entities have to be declared at compile time anyway.
- **Not implemented.** A push through the ESPHome Device Builder `/ws` API. Its protocol is not documented in anything available offline, and an unverifiable client would be a guess. It is listed as future work.

## D7. VIN retrieval

- **Context.** OBDb has no Mode 09, so the VIN cannot come from it, and a stock device cannot read it.
- **Options.** (a) Always-on VIN entity. (b) A two-phase flow: a probe firmware first, then the real one. (c) Manual entry only.
- **Choice.** (b) plus (c) as fallbacks. The probe firmware (same component, empty schedule, `read_vin: true`) reads Mode 09 PID 02 once, with a functional broadcast to `7DF`, and publishes it on a VIN text sensor. HA reads it, stores it in the config entry, and calls the `obd2_clear_vin` action, which clears the flag in flash and the published state. The final firmware has no VIN sensor at all.
- **Why.** An always-on entity leaks the VIN into HA state and the recorder. Mode 09 is read-only and standard.

## D8. Vehicle matching

- **Options.** (a) A hardcoded list. (b) Silent fuzzy pick. (c) A normalised-key match against the live repo index, always shown for confirmation.
- **Choice.** (c). Normalise to lowercase alphanumerics. Rank: exact match, then longest prefix, then NHTSA `Series`, then a small make alias table, then fuzzy suggestions. Exact and unambiguous prefix matches become the proposal. Fuzzy hits are only suggestions. The user can always override or search.
- **Why.** Section 5 forbids silently selecting a wrong repo and forbids hardcoding vehicles.

## D9. OBDb data access

- **Options.** (a) Bundle the data. (b) Download tarballs. (c) The org API for the index, `raw.githubusercontent.com` for files.
- **Choice.** (c). The repo list is cached for 24 hours with an ETag and honours `Retry-After` on 429. Signalsets come from `raw.githubusercontent.com/OBDb/<repo>/main/signalsets/v3/` (not API-rate-limited), and one `git/trees` call per repo discovers year files. Results are stored in HA `Store`.
- **Why.** Bundling would redistribute CC BY-SA data. Tarballs include test cases and are much larger. The unauthenticated API allows 60 requests an hour, so it is used only for the index and trees, with an optional token.

## D10. Model year and filters

- **Options.** (a) Merge every file. (b) Default plus the matching year file, with `commands[].filter` applied.
- **Choice.** (b). Load `default.json` plus any `YYYY-YYYY.json` whose range holds the year; the narrowest range wins for duplicate command keys. Apply `from`/`to`/`years`, including the inverted form (`from > to` means "up to `to`, or from `from`"). `dbgfilter` and `dbg` never exclude production signals. The standard `SAEJ1979` PIDs are prepended, because vehicle repos do not include them.
- **Why.** Verified against the corpus: year files are rare (about 1 repo in 80), and `dbgfilter` is debug metadata that the instructions explicitly forbid using for gating.

## D11. Parser design

- **Choice.** A pure, HA-free `obdb/` package with frozen dataclasses that keep the original dict for every object (unknown keys survive), a loader that fails per command rather than per file, and one decoder module.
- **Why.** Keeps the data model faithful ("preserve the original OBDb definitions") and testable without HA.

## D12. Signals versus commands

- **Choice.** Entities come from signals. Commands are grouped by `(hdr, rax, eax, pri, tst, cmd)`, one request serves every selected signal in the group, and the poll interval is the minimum `freq` over the selected signals' commands. It is never faster than the OBDb value.
- **Why.** Sections 5 and 7 require it. Duplicate rows of the same command (different filters) merge for the vehicle's year.

## D13. Safety

- **Choice.** The firmware allowlists services `01`, `21`, `22`, and `09` PID `02` (VIN only). There is no write, clear, reset, actuator, session-control or raw-frame path, and the API accepts no command text. The generator refuses commands with `din`/`dout` (diagnostic session changes) and any `proto` other than ISO 15765-4 CAN. Only one request is in flight, with a minimum gap. Polling begins only after other bus traffic is seen. Timeouts back off to a 60 s cap. The component stops transmitting on bus-off or when the bus goes idle.
- **Why.** Section 9: read-only, and loss of communication must not make the hardware spam the bus. The `22 F190` VIN service is also refused (the OBDb schema excludes it too).

## D14. Selection UI

- **Options.** (a) One huge multi-select. (b) YAML. (c) A menu-driven flow: category, then a multi-select of that category's signals, with shortcuts.
- **Choice.** (c). Menu steps for choose-by-category, suggested metrics, select all, clear, search, and an advanced "show hidden" toggle. Labels carry name, unit, ECU and metric. The selection is stored in `entry.options`.
- **Why.** Real signal sets hold hundreds to over a thousand signals; one list is unusable and `In` validation breaks on stale values.
- **Decoder findings from OBDb's test cases.** Scaled values are clamped to `min`/`max` after null ranges are applied (the Mach-E test cases expect `-1` for raw `-194 / 50`). All 14,427 `blsb` signals in the corpus are byte aligned, so `blsb` is implemented as little endian byte order of an aligned field only.

## D15. Entity mapping

- **Choice.** A table maps OBDb `unit` to an HA unit and device class. `rpm`, `degrees` and `scalar` get no device class. Percent gets `battery` only for the `stateOfCharge` metric. Enum maps become `SensorDeviceClass.ENUM` with options. `noyes`, `yesno`, `onoff` and `offon` become binary sensors. `measurement` is used only for numeric, non-enum values. Hidden and `ecu`-type signals are disabled by default.
- **Why.** Section 7: no semantically wrong classes. A test checks every mapping against HA's `DEVICE_CLASS_UNITS`.

## D16. Identity

- **Choice.** The device identity is the ESPHome MAC. The unique ID is `<mac>_<signal id>`, and the VIN lives only in the config entry, redacted in diagnostics and never in IDs or logs.

## D17. Coordinator

- **Choice.** A push-based `DataUpdateCoordinator` with `update_interval=None`, fed by state callbacks via `async_set_updated_data`. A 30 s timer re-evaluates freshness.
- **Why.** HA has nothing to poll. The firmware polls the vehicle.

## D18. Testing

- **Choice.** `pytest-homeassistant`, `aioclient_mock` for HTTP, a fake `aioesphomeapi` client, and fixtures taken from real OBDb files (Elantra, Mach-E, a 29-bit VW file, `SAEJ1979`). The OBDb `test_cases` frames are replayed through the decoder. The generated YAML is checked against golden output, and the ISO-TP core is compiled and run on the host with `g++`. `esphome config` runs as an optional check in a separate venv, because `aioesphomeapi` pins clash.

## D19. CAN driver: own `canbus` platform (found during implementation)

- **Context.** The research note said ESPHome's `esp32_can` supports the ESP32-C5. The configuration validates, but `esphome compile` fails at the link step with `undefined reference to twai_driver_install_v2` (and the other `twai_*_v2` calls). ESP-IDF 5.5.6's `components/driver/CMakeLists.txt` only builds the legacy `twai.c` when `NOT CONFIG_SOC_TWAI_SUPPORT_FD`, and the C5 supports TWAI-FD.
- **Options.** (a) Use `esp32_can` and accept a firmware that cannot be built. (b) Wait for ESPHome to port it. (c) Ship a small `canbus` platform, `obd2_twai_can`, on the new `esp_driver_twai` node API (`esp_twai_onchip.h`), which is what the vendor's Arduino example for this board uses.
- **Choice.** (c). It derives from `canbus::Canbus`, so `obd2_isotp` and ESPHome's `canbus` automations are unaffected. Frames are copied from the driver's RX callback into a FreeRTOS queue and drained from the ESPHome loop. Bus-off recovery goes through `twai_node_recover`. Both generated configurations (normal and VIN probe) were compiled and linked for the ESP32-C5.
- **Why.** It is the only route to a firmware that builds today. It must be replaced when ESPHome fixes `esp32_can` on FD capable chips.

---

## Open assumptions

1. **Not hardware-validated.** The ISO-TP component and `esp32_can` on the C5 under ESP-IDF were never run on hardware. Only the ISO-TP core logic is run on the host, and the generated YAML is validated with `esphome config`.
2. **Flash and PSRAM size are unknown.** The schematic has no module suffix. `psram` is not enabled.
3. **ESPHome versions.** The generated YAML pins ESP-IDF 5.5.6 and `min_version: 2026.11.0`. `obd2_twai_can` relies on the `esp_driver_twai` node API of ESP-IDF 5.5; ESP-IDF 6 or a fixed `esp32_can` may make it unnecessary or need changes (D19).
4. **Silent buses.** Vehicles whose CAN bus is silent until diagnosed will not poll under the bus-activity gate. The gate can be disabled in the options.
5. **Battery drain.** The board is powered from OBD pin 16 permanently. A low-power idle mode is future work.
6. **`dbgfilter` semantics are inferred** (it is ignored for production gating).
7. **Extended addressing (`eax`).** Implemented as: first data byte of each request is `eax`, and the first data byte of each reply is skipped. Not verified on a BMW.
8. **`fcm1`.** The ELM327 flow-control mode flag. Our ISO-TP always sends clear-to-send flow control, so it is informational.
9. **Reusing an `esphome` config entry** reads another integration's stored data (host, port, `noise_psk`). Manual entry is always available.
10. **OBDb licensing.** The data is CC BY-SA 4.0, nothing is bundled, and the maintainers ask to be contacted before a product ships (`support@clutch.engineering`). See `docs/ATTRIBUTION.md`.
