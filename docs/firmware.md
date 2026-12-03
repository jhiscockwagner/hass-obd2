# Firmware: configuration, generation, build and flash

The integration **generates** files; you **build and flash** them with ESPHome. It never runs the ESPHome compiler, never calls the ESPHome dashboard's private APIs and never edits `secrets.yaml` or any other project.

## 1. Required ESPHome configuration

* ESPHome 2026.11 or newer, with the `esp-idf` framework (the ESP32-C5 is not supported on Arduino). The generated file pins ESP-IDF 5.5.6.
* Your ESPHome `secrets.yaml` must define `wifi_ssid` and `wifi_password`; the generated file refers to them with `!secret`.
* The device must already be an ESPHome device in Home Assistant (the brief's assumption), or you enter its host, port and API key by hand.
* The API **encryption key** of the device is reused from the ESPHome integration, or generated if you enter the device manually (then it is written into the YAML and stored in the config entry).

What the generated YAML contains:

| Section | Setting |
|---|---|
| `esp32` | `variant: esp32c5`, `framework: esp-idf` 5.5.6 |
| `external_components` | local folder `obd2_components`: `obd2_isotp`, `obd2_twai_can` |
| `canbus` | `platform: obd2_twai_can`, TX GPIO23, RX GPIO24, 500 kbit/s (or 250), normal mode, RX queue 64 |
| `obd2_isotp` | the commands, read-only; minimum gap between requests, bus idle timeout, bus activity gate, status sensor |
| `api` | encrypted, `reboot_timeout: 0s`, `on_client_connected` refreshes the status stamp |
| `ota` | `platform: esphome`, encrypted with the same key |
| `wifi` | `!secret` credentials, `reboot_timeout: 0s`, no fallback hotspot |
| `sensor` | `adc` on GPIO1 with a ×12 divider factor (supply voltage, `disabled_by_default`) |
| `light` | WS2812 on GPIO27: blue while booting, green when Home Assistant is connected, amber when not |
| `logger` | INFO on USB Serial/JTAG |

The Wi-Fi and API reboot timeouts are disabled on purpose: the board lives in a car, away from your network for hours, and a reboot would throw away the latest readings it keeps for Home Assistant.

All raw-response text sensors and the status and voltage sensors are `disabled_by_default`, so the stock `esphome` integration does not create entities for them. This integration subscribes to them over its own API connection. ESPHome allows five simultaneous API connections by default.

## 2. Firmware generation

Generated automatically at the end of setup, from the options flow (*Regenerate firmware*) and when reconfiguring. Files are written to:

```
<config>/hass_obd2/<device-name>/
    <device-name>.yaml                 the firmware configuration
    <device-name>-vin-probe.yaml       only if you used VIN detection from the vehicle
    obd2_components/obd2_isotp/        ISO-TP client and scheduler (C++ and ESPHome glue)
    obd2_components/obd2_twai_can/     CAN platform for the ESP32-C5
    obd2-firmware-bundle.zip           all of the above in one download
```

You can download the YAML or the zip from the last setup step (links expire after an hour) or copy the YAML from the text box. Generation is deterministic and idempotent: the same selection gives the same file. The file contains the device's API encryption key, so keep it private; the download links are admin-only and expire after an hour. A header records the generator version and a `content-hash` of the body, so you can tell whether a file was edited by hand.

Each OBDb command becomes one `obd2_isotp` command with its CAN IDs, service and PID, the poll interval (exactly the OBDb `freq`, never faster) and a timeout (OBDb `tmo` in 4 ms units, else 300 ms). Signals that share a command share one request. Commands that are refused: any with `din`/`dout` (diagnostic session changes), any protocol other than ISO 15765-4 CAN, K-line commands, and the VIN DID `22 F190`. The number skipped is shown in the setup step.

Addressing: 11-bit commands use `hdr` as the request ID and `rax` (default `hdr + 8`) as the reply ID. 29-bit commands (a 4-digit `hdr`, or `pri`/`tst` set) use `pri << 24 | hdr << 8 | tst` for requests (defaults 0x18 and 0xF1), and `rax` (six digits or fewer under the command's priority, or the whole ID with eight digits) for replies. `eax` adds an extended-address byte to every frame.

### ESPHome export folder (optional)

*Options → Bus and GitHub settings → ESPHome export folder.* When set, every generation also writes `<device-name>.yaml` and `obd2_components/` straight into that folder, side by side as ESPHome expects (no subfolder, no zip). Nothing else in the folder is touched. The folder must be somewhere Home Assistant may write: inside the configuration directory, `/media`, or a path listed under `homeassistant: allowlist_external_dirs` in `configuration.yaml`; a relative path is taken relative to the configuration directory. On Home Assistant OS pick a folder that the ESPHome add-on can also see; if you are not sure one exists, use the zip download instead. A failed copy never blocks setup: the downloads always work because they are served from `<config>/hass_obd2/`.

## 3. Compile and flash

1. Get `<device-name>.yaml` and the `obd2_components` folder into your ESPHome configuration directory. Extract the zip there.
   * **Home Assistant OS / Supervised:** ESPHome runs in its own add-on container and cannot read `<config>/hass_obd2/`, so do not look for the files there. Use the **zip download** from the setup step (or the YAML text box) and upload it with the ESPHome add-on's file access (Samba share *addon_configs*, or the File editor / Studio Code Server add-on). Alternatively set an **ESPHome export folder** (see below) so Home Assistant copies the files for you.
   * **Container / Core installs** where ESPHome shares the Home Assistant configuration volume: copy from `<config>/hass_obd2/<device-name>/`, or set the export folder to your ESPHome directory.
2. Open the ESPHome dashboard (Device Builder), choose the new file and **Install**. The first installation over USB: connect the board's USB port and choose *Plug into this computer*, or `esphome run <device-name>.yaml` from a shell.
3. Later installations can use *Wirelessly* once the device is on Wi-Fi.
4. When the board is in the vehicle and the bus is active, the LED turns green once Home Assistant has connected.

Compile time for the first ESP32-C5 build is several minutes because the ESP-IDF toolchain is downloaded.

Not implemented: pushing the configuration to the ESPHome Device Builder through its WebSocket API. Its protocol is not documented in anything available offline, and an unverifiable client would be a guess. It is listed as future work in [limitations](limitations.md).

## 4. What the firmware does

* **Safety.** Only services `01`, `21` and `22` reads, plus `09 02` for the VIN in the probe build. The `obd2_isotp` Python validation rejects any other service at build time and the C++ engine refuses it again at run time. There is no API, action or service that accepts a command.
* **One request at a time**, with a minimum gap (default 25 ms) between requests.
* **No transmission until the bus is seen active** (default: any frame within the last 15 s). If the bus goes quiet, or the CAN controller goes bus-off, transmission stops.
* **Back-off.** A command that fails (timeout, negative response, send error) is retried at twice the interval, doubling up to 60 s, and resets on success. `7F xx 78` (response pending) extends the wait.
* **ISO-TP.** Single and multi-frame responses, flow control (continue to send, block size 0, STmin 1 ms), 11 and 29-bit IDs, extended addressing, a 512 byte limit, sequence checking and timeouts.
* **Output.** Each completed response is published as `<uptime_ms>:<hex of the full UDS reply>` on the command's text sensor. ESPHome keeps the last value of each, so after an outage Home Assistant receives the latest sample of every command on reconnect. The `OBD2 status` sensor publishes JSON (`up`, `bus`, counters) every 5 s and on every API connect.

## 5. The probe firmware (VIN)

See [vin.md](vin.md). It is the same components with an empty command list, a VIN sensor and an `obd2_clear_vin` API action.
