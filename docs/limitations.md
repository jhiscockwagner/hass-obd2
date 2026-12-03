# Supported vehicles and limitations

## Supported vehicles

Whatever OBDb documents **and** answers on the OBD2 connector's CAN lines:

* Vehicles with CAN on OBD2 pins 6 and 14 using ISO 15765-4 (11 or 29-bit IDs, 500 or 250 kbit/s). This covers essentially all cars sold in the US since 2008 and most elsewhere since about 2004.
* Signals that OBDb documents for your make, model and year. OBDb coverage varies enormously: some repositories have hundreds of signals, many are empty templates. Standard OBD-II PIDs (`SAEJ1979`) are added to every vehicle but a car only answers those it implements.
* Signals that need diagnostic-session changes (`din`/`dout`), K-line, J1850, ISO 9141 or a different transport are skipped.

Which signals work depends on the vehicle, trim, options, firmware level and ECU. A signal documented by OBDb for your model may not exist on your car. Nothing here is a guarantee of compatibility.

## Not validated on hardware

The ISO-TP component, the CAN driver, ADC readings and the behaviour on a real vehicle were **never run**. What has been verified: the configuration validates with `esphome config`, both firmware variants compile and link for the ESP32-C5 with ESP-IDF 5.5.6, the ISO-TP and scheduling logic passes a host test program, and all Home Assistant logic is tested against mocks and real OBDb data and test cases. Hardware-dependent work remaining: flash and PSRAM size check, CAN timing and sample point on a real bus, TX behaviour with no acknowledging node, ADC accuracy, 5 GHz Wi-Fi behaviour, bus-off recovery, and a first drive.

## Known limitations

* **Wrong bit rate can disturb a vehicle bus.** A node transmitting at the wrong rate produces error frames. The default is 500 kbit/s. Connect only to the OBD2 connector's pins 6/14.
* **Battery drain.** The board is powered from the connector's permanent supply (pin 16). A low-power idle mode is future work; unplug the board for long storage.
* **Silent buses.** A car whose bus is silent until diagnosed (some sleep behaviours) will not be polled, because the firmware waits for other traffic first. The gate can be turned off in the options (not recommended).
* **VIN from the vehicle** works for ISO 15765-4 11-bit vehicles only, needs the probe firmware, and is one shot.
* **Extended addressing (`eax`)** support (BMW style) is implemented from the OBDb field descriptions: the first data byte of each request is the address and the first byte of each reply is skipped. It is untested on a real vehicle. `fcm1` is informational: flow control frames are always sent.
* **Heavy polling is the user's choice.** Selecting many signals produces many requests; the firmware serializes them with a minimum gap and OBDb's own intervals, but a slow ECU can still be loaded. Prefer a small selection.
* **Unit changes.** OBDb units are used as documented. Home Assistant may convert displayed units; the underlying values are in OBDb's units.
* **Device builder push** (installing the firmware from Home Assistant) is not implemented; you build and flash in ESPHome.
* **ESPHome with ESP-IDF 6** will need the CAN platform revisited; the framework version is pinned in the generated YAML.
* **One vehicle per board**, one board per config entry.
* **Read-only by design.** No trouble code reading or clearing is offered; only signals documented by OBDb.

## Data sources and privacy

The only network services contacted are NHTSA vPIC (once per VIN, `VIN` sent) and GitHub (`api.github.com`, `raw.githubusercontent.com`: public repository names and files, no personal data). The VIN stays in the config entry.
