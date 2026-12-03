#pragma once

#include <string>
#include <vector>

#include "esphome/components/canbus/canbus.h"
#include "esphome/components/text_sensor/text_sensor.h"
#include "esphome/core/component.h"
#include "esphome/core/helpers.h"
#include "esphome/core/preferences.h"

#include "isotp_core.h"

namespace esphome {
namespace obd2_isotp {

// Polls OBD-II / UDS read services over CAN and publishes each response as the raw
// payload hex, prefixed by the device uptime, e.g. "123456:410C09FC". Nothing is
// decoded here; Home Assistant decodes with the OBDb signal definitions.
class Obd2IsoTp : public Component {
 public:
  void set_canbus(canbus::Canbus *canbus) { this->canbus_ = canbus; }
  void set_status_sensor(text_sensor::TextSensor *sensor) { this->status_sensor_ = sensor; }
  void set_vin_sensor(text_sensor::TextSensor *sensor) { this->vin_sensor_ = sensor; }
  void set_vin_token(uint32_t token) { this->vin_token_ = token; }
  void set_engine_config(uint32_t min_gap_ms, uint32_t bus_idle_ms, bool require_bus_activity, uint8_t padding,
                         uint8_t stmin_ms);
  void add_command(text_sensor::TextSensor *sensor, uint32_t tx_id, uint32_t rx_id, bool extended_ids, bool has_ea,
                   uint8_t ea, uint8_t service, const std::vector<uint8_t> &pid, uint32_t interval_ms,
                   uint32_t timeout_ms);

  // Call from the "obd2_clear_vin" API action: stops VIN reading permanently for
  // this firmware build and clears the published VIN.
  void clear_vin();
  // Call from api.on_client_connected so Home Assistant gets a fresh uptime stamp.
  void publish_status();

  void setup() override;
  void loop() override;
  void dump_config() override;
  float get_setup_priority() const override { return setup_priority::LATE; }

 protected:
  struct Command {
    text_sensor::TextSensor *sensor;
    uint32_t interval_ms;
  };

  void send_pending_();
  void handle_completed_();
  const char *state_name_(uint32_t now) const;

  canbus::Canbus *canbus_{nullptr};
  text_sensor::TextSensor *status_sensor_{nullptr};
  text_sensor::TextSensor *vin_sensor_{nullptr};
  uint32_t vin_token_{0};
  EngineConfig engine_config_;
  Engine engine_;
  std::vector<Command> commands_;
  ESPPreferenceObject vin_pref_;
  HighFrequencyLoopRequester high_freq_;
  uint32_t last_status_{0};
  bool status_dirty_{true};
  uint8_t last_state_{255};
};

}  // namespace obd2_isotp
}  // namespace esphome
