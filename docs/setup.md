# Installation and setup

## 1. Install the integration

**Manual:** copy `custom_components/hass_obd2` to `<config>/custom_components/hass_obd2` and restart Home Assistant.

**HACS:** *HACS → ⋮ → Custom repositories*, add this repository as type *Integration*, install **hass OBD2**, restart.

The integration needs Home Assistant 2026.12 or newer. It depends on `aioesphomeapi` (already installed by the ESPHome integration) and the `http` component.

## 2. Add a vehicle

*Settings → Devices & services → Add integration → hass OBD2.* One entry is one vehicle and one board; add the integration again for a second car with its own board.

1. **Device.** Choose an ESPHome device Home Assistant already knows (the host, port and API key are copied from it), or enter host, port, the node name and the API encryption key. Leave the key empty to generate one. The integration connects once to confirm the device and learns its MAC address, which becomes the stable identity of the entry.
2. **Vehicle.** Choose how to identify the car:
   * *Read the VIN from the vehicle*: needs the one-time probe firmware, see [vin.md](vin.md).
   * *Test the connection only*: the same one-time probe firmware, but the flow stops after one VIN request. It checks the board, the vehicle and Home Assistant talk to each other, reports the device, CAN bus state and supply voltage and the masked VIN, and saves nothing (no NHTSA or OBDb lookup). If it fails it says whether the board is unreachable, is not running the probe firmware, sees no CAN traffic, or sees traffic but gets no VIN answer.
   * *Type the VIN*.
   * *No VIN*: type make, model and model year. Nothing is verified.
3. **Confirm.** For a VIN you see the NHTSA decoding (make, model, year, type, body, trim, engine, fuel) and any NHTSA warnings, including a bad check digit. You can correct make, model and year before continuing.
4. **OBDb repository.** The integration proposes the matching repository, lists the other candidates and a "search all repositories" option. Nothing is chosen silently. If OBDb has no repository for the car, the proposal is empty and you can search, or pick `SAEJ1979` (standard OBD-II PIDs only).
5. **Signals.** A menu lets you choose by category, search, add OBDb's suggested metrics (preselected), select everything shown, clear, or show hidden signals. Select at least one. See [obdb.md](obdb.md#signal-selection).
6. **Firmware.** The configuration is generated. Install it with ESPHome ([firmware.md](firmware.md#3-compile-and-flash)). Submitting the step creates the entry; entities appear as unavailable until the new firmware is running and Home Assistant has connected.

## 3. Change things later

* **Options** (*Configure* on the entry): change the selected signals, change the CAN bit rate, the bus-activity gate and an optional GitHub token, or regenerate the firmware. No VIN is needed. Saving reloads the entry. After changing the selection, bit rate or bus settings, **regenerate and install the firmware**, otherwise the board keeps polling the old command set.
* **Reconfigure** (⋮ menu): change the device address or key, or the vehicle (make, model, year) and OBDb repository. The stored VIN is kept, and the earlier selection is carried over where the signals still exist.
* **Action `hass_obd2.refresh_definitions`** downloads the OBDb files again, see [obdb.md](obdb.md#updating-signal-definitions).

## 4. Several vehicles

Each board and car is a separate config entry with its own device, entities and generated files. The same ESPHome device cannot be added twice.
