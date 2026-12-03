#include "obd2_isotp.h"

#include <cinttypes>
#include <cstdio>

#include "esphome/core/hal.h"
#include "esphome/core/log.h"

namespace esphome {
namespace obd2_isotp {

static const char *const TAG = "obd2_isotp";
static constexpr uint32_t STATUS_INTERVAL_MS = 5000;
static constexpr uint32_t VIN_PREF_KEY = 0x0B2D1550U;

void Obd2IsoTp::set_engine_config(uint32_t min_gap_ms, uint32_t bus_idle_ms, bool require_bus_activity,
                                  uint8_t padding, uint8_t stmin_ms) {
  this->engine_config_.min_gap_ms = min_gap_ms;
  this->engine_config_.bus_idle_ms = bus_idle_ms;
  this->engine_config_.require_bus_activity = require_bus_activity;
  this->engine_config_.padding = padding;
  this->engine_config_.stmin_ms = stmin_ms;
}

void Obd2IsoTp::add_command(text_sensor::TextSensor *sensor, uint32_t tx_id, uint32_t rx_id, bool extended_ids,
                            bool has_ea, uint8_t ea, uint8_t service, const std::vector<uint8_t> &pid,
                            uint32_t interval_ms, uint32_t timeout_ms) {
  Request r;
  r.target.tx_id = tx_id;
  r.target.rx_id = rx_id;
  r.target.extended = extended_ids;
  r.target.rx_mask = extended_ids ? 0x1FFFFFFF : 0x7FF;
  r.target.has_ea = has_ea;
  r.target.ea = ea;
  r.service = service;
  r.pid_len = static_cast<uint8_t>(pid.size() > 2 ? 3 : pid.size());
  for (size_t i = 0; i < pid.size() && i < 2; i++)
    r.pid[i] = pid[i];
  r.timeout_ms = timeout_ms;
  // The engine refuses anything but the allowlisted read services.
  if (this->engine_.add_command(r, interval_ms) < 0) {
    ESP_LOGE(TAG, "Refused command: service 0x%02X is not an allowed read request", service);
    return;
  }
  this->commands_.push_back({sensor, interval_ms});
}

void Obd2IsoTp::setup() {
  this->engine_.configure(this->engine_config_);
  this->canbus_->add_callback([this](uint32_t can_id, bool extended_id, bool rtr, const std::vector<uint8_t> &data) {
    if (rtr)
      return;
    Frame f;
    f.id = can_id;
    f.extended = extended_id;
    f.dlc = static_cast<uint8_t>(data.size() > 8 ? 8 : data.size());
    for (uint8_t i = 0; i < f.dlc; i++)
      f.data[i] = data[i];
    this->engine_.on_frame(f, millis());
  });
  if (this->vin_sensor_ != nullptr) {
    this->vin_pref_ = global_preferences->make_preference<uint32_t>(VIN_PREF_KEY);
    uint32_t cleared = 0;
    const bool done = this->vin_pref_.load(&cleared) && cleared == this->vin_token_;
    this->engine_.enable_vin_read(!done);
    ESP_LOGI(TAG, "VIN read %s", done ? "already cleared for this firmware" : "enabled (one shot)");
  }
}

void Obd2IsoTp::loop() {
  const uint32_t now = millis();
  this->engine_.set_bus_off(this->canbus_->get_status().bus_off);
  this->send_pending_();
  this->handle_completed_();

  if (this->engine_.in_flight())
    this->high_freq_.start();
  else
    this->high_freq_.stop();

  const uint8_t state = static_cast<uint8_t>(this->engine_.bus_state(now));
  if (state != this->last_state_) {
    this->last_state_ = state;
    this->status_dirty_ = true;
  }
  if (this->status_dirty_ || now - this->last_status_ >= STATUS_INTERVAL_MS)
    this->publish_status();
}

void Obd2IsoTp::send_pending_() {
  Frame tx;
  const uint32_t now = millis();
  if (!this->engine_.poll_tx(&tx, now))
    return;
  const auto err = this->canbus_->send_data(tx.id, tx.extended, false, tx.data, tx.dlc);
  this->engine_.tx_result(err == canbus::ERROR_OK, now);
}

void Obd2IsoTp::handle_completed_() {
  Completed c;
  while (this->engine_.take_completed(&c)) {
    if (c.is_vin) {
      std::string vin;
      if (c.ok && extract_vin(c.payload, &vin) && this->vin_sensor_ != nullptr) {
        this->vin_sensor_->publish_state(vin);
        ESP_LOGI(TAG, "VIN read from the vehicle (not logged)");
      }
      continue;
    }
    if (!c.ok) {
      ESP_LOGD(TAG, "Command %u failed: error=%u nrc=0x%02X", static_cast<unsigned>(c.index),
               static_cast<unsigned>(c.error), c.nrc);
      continue;
    }
    char stamp[24];
    std::snprintf(stamp, sizeof(stamp), "%" PRIu64 ":", millis_64());
    this->commands_[c.index].sensor->publish_state(std::string(stamp) + to_hex(c.payload));
  }
}

const char *Obd2IsoTp::state_name_(uint32_t now) const {
  switch (this->engine_.bus_state(now)) {
    case BusState::ACTIVE:
      return "active";
    case BusState::IDLE:
      return "idle";
    case BusState::BUS_OFF:
      return "bus_off";
    default:
      return "waiting";
  }
}

void Obd2IsoTp::publish_status() {
  if (this->status_sensor_ == nullptr)
    return;
  const uint32_t now = millis();
  const Stats &s = this->engine_.stats();
  char buf[160];
  std::snprintf(buf, sizeof(buf),
                "{\"v\":1,\"up\":%" PRIu64 ",\"bus\":\"%s\",\"req\":%" PRIu32 ",\"ok\":%" PRIu32 ",\"err\":%" PRIu32
                ",\"to\":%" PRIu32 ",\"cmds\":%u}",
                millis_64(), this->state_name_(now), s.requests, s.ok, s.errors, s.timeouts,
                static_cast<unsigned>(this->commands_.size()));
  this->status_sensor_->publish_state(buf);
  this->last_status_ = now;
  this->status_dirty_ = false;
}

void Obd2IsoTp::clear_vin() {
  this->engine_.enable_vin_read(false);
  if (this->vin_sensor_ == nullptr)
    return;
  const uint32_t token = this->vin_token_;
  this->vin_pref_.save(&token);
  global_preferences->sync();
  this->vin_sensor_->publish_state("cleared");
  ESP_LOGI(TAG, "VIN reading cleared for this firmware");
}

void Obd2IsoTp::dump_config() {
  ESP_LOGCONFIG(TAG,
                "OBD-II ISO-TP (read only):\n"
                "  Commands: %u\n"
                "  Minimum request gap: %" PRIu32 " ms\n"
                "  Require bus activity: %s\n"
                "  Bus idle timeout: %" PRIu32 " ms\n"
                "  VIN read: %s",
                static_cast<unsigned>(this->commands_.size()), this->engine_config_.min_gap_ms,
                YESNO(this->engine_config_.require_bus_activity), this->engine_config_.bus_idle_ms,
                YESNO(this->engine_.vin_read_enabled()));
}

}  // namespace obd2_isotp
}  // namespace esphome
