# Architecture

## Overview

```mermaid
flowchart LR
    car[Vehicle OBD2 port<br/>CAN 500 kbit/s] <--> board
    subgraph board[ESP32-C5 board - ESPHome]
        can[obd2_twai_can<br/>CAN driver] --> isotp[obd2_isotp<br/>ISO-TP, scheduler,<br/>safety allowlist]
        isotp --> ts[text sensor per command<br/>uptime:hex payload]
    end
    ts -- ESPHome API, Noise encrypted --> link
    subgraph ha[Home Assistant - hass_obd2]
        link[api/esphome_link] --> coord[coordinator<br/>decode, freshness]
        coord --> ent[sensors and binary sensors]
        nhtsa[api/nhtsa] --> flow[config flow]
        gh[api/github + loader] --> flow
        gh --> coord
        flow --> gen[firmware/generator]
    end
    nhtsa -.-> vpic[(NHTSA vPIC)]
    gh -.-> obdb[(OBDb on GitHub)]
    gen -. files you build and flash .-> board
```

## Who does what

| Concern | Firmware (ESP32-C5) | Home Assistant |
|---|---|---|
| CAN driver, ISO-TP, flow control, timeouts | yes | no |
| Which requests are sent, when, how often | enforces (allowlist, one in flight, gap, back-off, bus gate) | decides (from the selection and OBDb `freq`), via the generated YAML |
| Decoding, scaling, units, enum maps, null ranges | **never** | **only here** (`obdb/decoder.py`) |
| Latest value while offline | keeps the last raw sample per command | receives it on reconnect |
| VIN | reads Mode 09 PID 02 once (probe build) | stores and decodes it |
| Entities, availability, attributes | no | yes |

Decoding lives in one place so a fix to an OBDb definition never needs a reflash, and so the decoder can be tested against OBDb's own test cases. The firmware reports **raw bytes**, which also means it needs no per-signal knowledge. (Decisions D2 and D3 in `decisions.md`.)

## Transport

Home Assistant opens its **own** ESPHome API connection (`aioesphomeapi`, `ReconnectLogic`, Noise encryption) and subscribes to the device's states. The stock `esphome` integration keeps working beside it; the OBD2 text sensors are `disabled_by_default` there. The firmware publishes:

* one text sensor per command, named `OBD2 raw <8 hex digits>` where the digits are the first eight characters of the SHA-256 of the command key `hdr/rax/eax/pri/tst/service+pid`. Home Assistant computes the same name, so no table is exchanged. The value is `<uptime_ms>:<hex of the UDS reply>`.
* `OBD2 status`: JSON with the uptime, bus state and counters.
* `OBD2 supply voltage` (ADC) and, in the probe build only, `OBD2 VIN`.

### Timestamps and offline buffering

The car has no network, so the device cannot know the wall clock. Each sample carries the device uptime; the status sensor carries the uptime at its own publication. Home Assistant sets `boot_time = now - status.uptime` and `sampled_at = boot_time + sample.uptime`. ESPHome replays the last value of every sensor when a client connects (and the firmware re-publishes the status on connect), so after an outage every entity gets its most recent sample with its real age. The estimate error is bounded by the status publication interval (5 s). If no status arrives within 5 s, samples are treated as live.

## Home Assistant side

| Module | Role |
|---|---|
| `obdb/` | pure Python, no Home Assistant imports: models, parser, year filtering and layering, matcher, decoder, units, selection, catalog |
| `api/nhtsa.py`, `api/github.py`, `api/loader.py`, `api/cache.py` | HTTP clients (aiohttp session of Home Assistant), ETag and TTL cache in `.storage` |
| `api/esphome_link.py` | the device connection and parsing of what it publishes |
| `coordinator.py` | push based `DataUpdateCoordinator` (`update_interval=None`), decoding, synthetic signals, freshness |
| `entity.py`, `sensor.py`, `binary_sensor.py` | entities |
| `config_flow.py`, `signal_flow.py` | config, reconfigure and options flows, signal selection |
| `firmware/` | YAML generator, bundle writer and download view, and the ESPHome external components |
| `diagnostics.py` | redacted diagnostics |

The coordinator never polls: the firmware polls the car, and each pushed state calls `async_set_updated_data`. A 30 s timer re-evaluates freshness.

## Vehicle selection data flow

VIN → NHTSA (once, cached) → make, model, year (confirmed or corrected by you) → repository index (cached) → proposal and override → `signalsets/v3` files for the model year (cached, ETag) → catalog → your selection → generated YAML. Details in [vin.md](vin.md) and [obdb.md](obdb.md).

## Request scheduling

The selected signals are grouped by command key `(hdr, rax, eax, pri, tst, service+pid)`. One request serves every selected signal of a command, and its interval is the command's OBDb `freq`. In the firmware a single engine picks the due command with the earliest deadline, keeps one request in flight, waits the minimum gap, and applies back-off on failure. See [firmware.md](firmware.md#4-what-the-firmware-does).

## Assumptions and open points

Listed in [limitations.md](limitations.md) and, with the reasoning, in `decisions.md`.
