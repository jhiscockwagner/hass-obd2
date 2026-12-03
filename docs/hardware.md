# Hardware

Source of truth: the supplied WeAct Studio *CANFD DevBoard V1 (ESP32-C5)* README, examples and schematic (`WeAct-ESP32C5CANFD_DevBoardV1 SchDoc.pdf`). Nothing below is assumed beyond those files.

| Item | Detail |
|---|---|
| Module | ESP32-C5-WROOM-1 (the schematic carries no module suffix, so **flash and PSRAM size are unknown**; the generated configuration does not enable PSRAM) |
| CAN transceiver | SIT1051ATK/3, `STB` tied low (always in normal mode), transient protection on CANH/CANL |
| MCU-to-transceiver pins | TX = **GPIO23**, RX = **GPIO24**. These are **internal** nets (CAN_TXD / CAN_RXD) between the ESP32-C5 and the transceiver. Nothing is ever wired to them; see [Wiring](#wiring) |
| OBD2 connector | CAN_H = pin 6, CAN_L = pin 14, battery (+) = pin 16, ground = pins 4 and 5. **CAN only (ISO 15765-4); there is no K-line or J1850 on the connector.** |
| Supply voltage sense | **GPIO1** through a 51 kΩ / 510 kΩ / 51 kΩ divider, i.e. a factor of (51+510+51)/51 = 12. The vendor example computes `analogReadMilliVolts(1) * (51+510+51) / 51` |
| Status LED | WS2812 on **GPIO27** (GRB order, from the vendor `LedStrip` example). GPIO27 is a strapping pin |
| User key | GPIO28 (strapping pin; not used by this project) |
| USB | GPIO13/GPIO14 (USB Serial/JTAG) for flashing and logs |
| Expansion | 18 pin FPC connector (GPIO0, 2-12, 25, 26, 3.3 V, 5 V, GND), unused here |

## Wiring

The vehicle's CAN bus is connected to the board **only through the OBD2 connector** (the OBD2 variant of the board, schematic part P1): CAN_H on pin 6 and CAN_L on pin 14. Those lines pass through the transient protection to the SIT1051ATK/3 transceiver, which is already routed on the board to GPIO23 (TX) and GPIO24 (RX). **Do not wire anything to GPIO23 or GPIO24**, and do not connect CAN_H/CAN_L to any GPIO or to the 18 pin expansion connector: the ESP32-C5 pins are 3.3 V logic and must never see the vehicle bus directly.

```mermaid
flowchart LR
    subgraph obd[Vehicle OBD2 connector]
        h[pin 6 CAN_H]
        l[pin 14 CAN_L]
        gnd[pins 4, 5 ground]
        bat[pin 16 battery +]
    end
    subgraph brd[WeAct CANFD DevBoard V1, OBD2 variant]
        prot[transient protection] --> xcvr[SIT1051ATK/3 transceiver]
        xcvr -- "CAN_TXD = GPIO23<br/>CAN_RXD = GPIO24<br/>(internal, not user wired)" --> mcu[ESP32-C5]
        reg[6-36 V supply] --> mcu
    end
    h --> prot
    l --> prot
    gnd --> reg
    bat --> reg
```

If you have the variant with the 3-pin 3.81 mm screw terminal (J4: CAN_H, CAN_L, GND) instead of the OBD2 plug, wire it to an OBD2 plug or breakout as CAN_H to pin 6, CAN_L to pin 14 and GND to pin 4 or 5, and supply the 6-36 V input (J3: VIN, GND) from pin 16 and pin 4 or 5. Use the 120 Ω termination switch **off** on a vehicle: the bus is already terminated at both ends.

## Implications

* The board is powered from OBD2 pin 16 (permanent battery feed in most cars), so it draws current when the car is parked. See [limitations](limitations.md#battery-drain).
* Only CAN vehicles can be read. OBDb commands for K-line (`proto: 9141-2` / `14230`) are skipped.
* The ESP32-C5 supports TWAI-FD. ESP-IDF 5.5 does not build its legacy classic TWAI driver for FD-capable chips, so ESPHome's built-in `esp32_can` platform **does not link** on this board. This project ships its own `canbus` platform, `obd2_twai_can`, that uses the new `esp_driver_twai` node API (see [firmware.md](firmware.md)).
* Classic CAN at 500 kbit/s (default) or 250 kbit/s is used. CAN FD is not used on OBD2.
* The ESP32-C5 is dual band. Check that your access point offers the band you expect.

## Not validated

No part of this firmware has been run on this board. The ISO-TP logic is exercised on a host with a test program, the generated YAML is validated by `esphome config`, and the firmware compiles and links with ESP-IDF 5.5.6. ADC accuracy, CAN timing and real vehicle behaviour are untested.
