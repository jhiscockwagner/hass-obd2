#pragma once

#ifdef USE_ESP32

#include "esphome/components/canbus/canbus.h"
#include "esphome/core/component.h"

#include <esp_twai.h>
#include <esp_twai_onchip.h>
#include <freertos/FreeRTOS.h>
#include <freertos/queue.h>

namespace esphome::obd2_twai_can {

enum CanMode : uint8_t {
  CAN_MODE_NORMAL = 0,
  CAN_MODE_LISTEN_ONLY = 1,
};

// Received frames are copied from the driver ISR callback into a FreeRTOS queue and
// handed to the ESPHome canbus loop.
struct RxItem {
  uint32_t id;
  uint8_t dlc;
  bool extended;
  bool rtr;
  uint8_t data[8];
};

class Obd2TwaiCan final : public canbus::Canbus {
 public:
  void set_rx(int rx) { this->rx_ = rx; }
  void set_tx(int tx) { this->tx_ = tx; }
  void set_mode(CanMode mode) { this->mode_ = mode; }
  void set_tx_queue_len(uint32_t len) { this->tx_queue_len_ = len; }
  void set_rx_queue_len(uint32_t len) { this->rx_queue_len_ = len; }
  canbus::CanStatus get_status() override;
  void dump_config() override;

 protected:
  bool setup_internal() override;
  canbus::CanEventFlags get_events() override;
  canbus::Error send_message(struct canbus::CanFrame *frame) override;
  canbus::Error read_message(struct canbus::CanFrame *frame) override;

  static bool on_rx_done_(twai_node_handle_t handle, const twai_rx_done_event_data_t *edata, void *user_ctx);
  static bool on_state_change_(twai_node_handle_t handle, const twai_state_change_event_data_t *edata,
                               void *user_ctx);

  int rx_{-1};
  int tx_{-1};
  CanMode mode_{CAN_MODE_NORMAL};
  uint32_t tx_queue_len_{8};
  uint32_t rx_queue_len_{64};
  twai_node_handle_t node_{nullptr};
  QueueHandle_t rx_queue_{nullptr};
  volatile bool bus_off_{false};
  volatile uint32_t rx_dropped_{0};
  bool recovering_{false};
};

}  // namespace esphome::obd2_twai_can

#endif
