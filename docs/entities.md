# Entities

Every selected signal becomes one entity under a device named after the vehicle. The unique ID is `<device MAC>_<OBDb signal id>`; the entity ID is derived from the device and signal names. Neither contains the VIN, and both stay the same across reloads and OBDb updates.

## Mapping from OBDb

| OBDb | Home Assistant |
|---|---|
| `name` | entity name |
| `fmt.unit` | unit of measurement and device class, from a fixed table (checked in tests against Home Assistant's allowed units) |
| `fmt.map` | enum sensor (`device_class: enum`, `options` = the map values); an unmapped raw value is `unknown` |
| unit `noyes`, `offon` | binary sensor, on = 1 |
| unit `yesno`, `onoff` | binary sensor, on = 0 |
| unit `hex`, `ascii` | text sensor |
| everything else numeric | numeric sensor |
| `suggestedMetric` | the only source of binary sensor classes (`checkEngineLightOn` → problem, `pluggedIn` → plug, `isCharging` → battery charging); `stateOfCharge` with `%` → battery; `odometer`/`distanceSinceDTCsCleared` → `total_increasing` |
| `hidden`, path `ECU` | disabled by default |
| path `DTCs`, `OBD`, `ECU`, `Monitors`, `Clocks` | diagnostic entity category |

`rpm`, `percent` (other than state of charge), `degrees`, `scalar` and `unknown` units get **no** device class. `state_class: measurement` is set only for numeric values; enum, binary and text entities have none. Entities carry the OBDb attribution.

## Decoding

`bix` counts bits from the most significant bit of the first data byte, after the service and PID echo. `blsb` reads byte-aligned fields little endian. Then: sign extension, `raw × mul ÷ div + add`, null ranges (`nullmin` is "at or below", `nullmax` "at or above" → `unknown`), and finally the value is clamped to `min` and `max`. The decoder is verified against OBDb's own test cases (435 responses).

## Attributes

`sampled_at` (when the value was measured, computed from the device uptime stamp), `replayed` (true if the value was received after the fact, e.g. after an outage), `obd_signal`, `obd_command`.

## Availability

* Disconnected from the ESPHome device → every vehicle entity is **unavailable**.
* After reconnecting, the device replays the last sample of each command. A replayed value is shown only if it is not older than `max(10 × poll interval, 5 minutes)`; older values stay unavailable until a fresh poll arrives.
* While connected, a value older than that limit also becomes unavailable (the car is off and polling has stopped), checked every 30 s.
* A reading in a null range is `unknown`, not unavailable.

## Diagnostic entities

| Entity | Meaning |
|---|---|
| Device connected | Home Assistant ↔ ESPHome device (always available) |
| Vehicle bus active | the board sees CAN traffic |
| Supply voltage | OBD2 pin 16, from the board's ADC divider |
| Last sample | time of the newest sample |
| Request errors (disabled by default) | requests without a valid answer since the device booted |

## Diagnostics download

Redacted: VIN, API key, host, MAC, GitHub token and the selected signal list. It contains counts, repository, signal-set files and version, skipped commands, parse issues, last communication and sample times, and the last error.
