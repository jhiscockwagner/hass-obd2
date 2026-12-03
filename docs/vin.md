# VIN and NHTSA

## VIN detection

OBDb's schema only knows services `01`, `21` and `22`; it has no Mode 09, so the VIN cannot come from OBDb. A stock device cannot read it either, so reading it from the car is a two-phase flow:

1. **Probe firmware.** The setup step generates `<device-name>-vin-probe.yaml`: the same components with no commands, a VIN text sensor and an `obd2_clear_vin` action. Install it with ESPHome (see [firmware.md](firmware.md#3-compile-and-flash)), connect the board to the car and switch the ignition on.
2. **Read.** On submitting the next step the integration connects to the board and waits up to 45 s. The firmware reads Mode 09 PID 02 once: first as a functional broadcast to `0x7DF`, then to `0x7E0`, alternating up to 8 attempts three seconds apart, and only while the bus is active.
3. **Clear the flag.** When the integration has the VIN it calls `obd2_clear_vin`. That clears the one-shot flag (stored in flash against a token unique to that firmware build) and publishes `cleared`, so the VIN is never read again by that firmware and is not left in the device state.
4. Install the final firmware (generated at the end of setup). It has no VIN sensor at all.

If the VIN does not arrive, you get an error on the same step and can retry, or go back and type the VIN. The one-shot flag can be reset by flashing a newly generated probe firmware.

Limits: only 11-bit OBD-II (ISO 15765-4) vehicles answer the broadcast; 29-bit and non-standard vehicles may not, in which case enter the VIN by hand.

The VIN is stored **only in the config entry data**. It is never part of an entity ID, a unique ID, a log line (logs show the first three characters followed by asterisks), a generated file or a diagnostics download (redacted; only the masked form is shown).

## NHTSA vPIC

* Endpoint: `https://vpic.nhtsa.dot.gov/api/vehicles/DecodeVinValuesExtended/{VIN}?format=json`.
* The VIN is validated locally first (17 characters, no I, O or Q). A wrong **check digit** only produces a warning: many non-US VINs do not use it, and NHTSA decodes them anyway.
* One request per VIN, ever: a complete result is cached in Home Assistant's `.storage` for 90 days, keyed by a hash of the VIN, never by the VIN. NHTSA is never queried during normal operation.
* NHTSA always answers HTTP 200 and reports problems in `ErrorCode`. The integration extracts make, model, year, vehicle type, series, trim, body, fuel, engine, drive type, manufacturer and electrification level and keeps the NHTSA error text for display.
* Handled: invalid VIN (rejected locally, no request), incomplete decoding (shown, you can correct it), no vehicle match, service unavailable (HTTP 5xx, timeout, connection failure), rate limiting (HTTP 429, `Retry-After` kept) and malformed responses. After any failure you choose between retrying the VIN and entering make, model and year yourself.

## Matching powertrain variants

OBDb often has separate repositories for powertrain variants (for example `Toyota-RAV4` and `Toyota-RAV4-Hybrid`), but NHTSA reports the base model (`RAV4`) and puts the designation in other fields. The matcher therefore also looks at the electrification level, primary and secondary fuel type, series, trim and model text to detect `hybrid`, `phev`, `ev` and `diesel` vehicles, and proposes the matching variant repository (`-Hybrid`, `-PHEV`, `-Prime`, `-EV`, `-Diesel`…) ahead of the base model. A plug-in hybrid falls back to a hybrid repository if there is no PHEV one, and to the base model if there is no variant repository at all. Mild hybrids use the base model. You can still pick any repository by hand.
