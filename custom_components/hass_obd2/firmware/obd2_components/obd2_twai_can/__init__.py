"""CAN bus platform for chips whose legacy TWAI driver is unavailable (ESP32-C5).

ESPHome's ``esp32_can`` links against the legacy ``driver/twai.h`` API. ESP-IDF 5.5
does not build that driver for TWAI-FD capable chips such as the ESP32-C5, so
``esp32_can`` fails to link there. This platform uses the node API of
``esp_driver_twai`` (``esp_twai_onchip.h``) instead.
"""

CODEOWNERS = ["@hass-obd2"]
DEPENDENCIES = ["esp32"]
