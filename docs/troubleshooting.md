# Troubleshooting

| Symptom | Likely cause and action |
|---|---|
| Setup: *Could not connect to the device* | Check host/port and that the device is online. Try the IP address. The ESPHome API port is 6053. |
| *The encryption key does not match* / *requires an API encryption key* | Copy the key from the device's YAML (`api: encryption: key`) or from the ESPHome integration entry. |
| *No VIN received* | The probe firmware must be installed and running, the board connected to the car with ignition on, and the bus active (wait a few seconds after ignition). Some cars answer the broadcast only with the engine running. Otherwise type the VIN. |
| NHTSA step fails | *rate_limited*: wait and retry. *unavailable*: NHTSA is down, retry or enter make, model and year. *no_match*: the VIN is not in NHTSA; enter the vehicle manually. |
| No repository proposed | OBDb has no repository with that make and model name. Search all repositories (try the model only), or use `SAEJ1979` for standard PIDs. |
| *GitHub rate limit reached* | Wait for the reset time, or add a GitHub token (Options → Bus and GitHub settings). The repository list is cached for 24 h, so this is rare. |
| The repository has no signals | Many OBDb repositories are empty templates. Choose another repository or `SAEJ1979`. |
| All entities unavailable | *Device connected* is off: check Wi-Fi, the key and that the new firmware is installed. Entities are unavailable by design while the board is disconnected. |
| Device connected, entities unavailable | The board is connected but has no samples. See *Vehicle bus active* and the diagnostics entities. |
| *Vehicle bus active* is off | No CAN traffic. Ignition on? Many cars keep the bus asleep with the ignition off. Check the CAN bit rate (Options): 500 kbit/s is nearly universal on OBD2 pin 6/14, some older and heavy-duty vehicles use 250. With *Only poll while the bus is active* disabled the board would transmit regardless; leave it enabled unless you know why. |
| Bus active but a signal stays unavailable | The car does not answer that request (the ECU is not fitted or the signal is for other trims). The request is retried with back-off up to every 60 s. Check *Request errors* and the log. |
| Values wrong or odd | Compare with the OBDb repository's `tests/test_cases`. Report decoding problems to OBDb; after the fix call `hass_obd2.refresh_definitions`. |
| Values from hours ago | They are unavailable after `max(10 × interval, 5 min)`. A value shown with `replayed: true` was received after an outage; `sampled_at` is when it was measured. |
| Entities for removed signals | Delete them in the entity registry. |
| ESPHome install fails with `twai_*_v2` link errors | You are using the stock `esp32_can` platform. The generated file uses `obd2_twai_can`; make sure the `obd2_components` folder was copied next to the YAML. |
| I cannot find the firmware files from ESPHome (Home Assistant OS) | ESPHome runs in a separate container and cannot see `<config>/hass_obd2/`. Download the zip from the setup step, or set an *ESPHome export folder* in the options ([firmware.md](firmware.md#esphome-export-folder-optional)). |
| ESPHome: `Component not found: obd2_isotp` | The `obd2_components` folder is not next to the YAML file. |
| Logs | Add `custom_components.hass_obd2: debug` under `logger:` in `configuration.yaml`, and `logger: level: DEBUG` in the firmware YAML (USB or `esphome logs`). VINs are never logged in full. |
| Diagnostics | *Settings → Devices & services → hass OBD2 → ⋮ → Download diagnostics*. |
