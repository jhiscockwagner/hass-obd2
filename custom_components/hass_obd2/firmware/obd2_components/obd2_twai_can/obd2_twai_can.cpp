#ifdef USE_ESP32

#include "obd2_twai_can.h"

#include <cstring>

#include "esphome/core/log.h"

namespace esphome::obd2_twai_can {

static const char *const TAG = "obd2_twai_can";
static constexpr int TX_ENQUEUE_TIMEOUT_MS = 20;

static uint32_t bitrate_for(canbus::CanSpeed speed) {
  switch (speed) {
    case canbus::CAN_50KBPS:
      return 50000;
    case canbus::CAN_100KBPS:
      return 100000;
    case canbus::CAN_125KBPS:
      return 125000;
    case canbus::CAN_250KBPS:
      return 250000;
    case canbus::CAN_500KBPS:
      return 500000;
    case canbus::CAN_800KBPS:
      return 800000;
    case canbus::CAN_1000KBPS:
      return 1000000;
    default:
      return 0;
  }
}

bool Obd2TwaiCan::on_rx_done_(twai_node_handle_t handle, const twai_rx_done_event_data_t *, void *user_ctx) {
  auto *self = static_cast<Obd2TwaiCan *>(user_ctx);
  BaseType_t woken = pdFALSE;
  for (int i = 0; i < 16; i++) {
    RxItem item{};
    twai_frame_t frame{};
    frame.buffer = item.data;
    frame.buffer_len = sizeof(item.data);
    if (twai_node_receive_from_isr(handle, &frame) != ESP_OK)
      break;
    item.id = frame.header.id;
    item.extended = frame.header.ide;
    item.rtr = frame.header.rtr;
    item.dlc = frame.header.dlc > 8 ? 8 : static_cast<uint8_t>(frame.header.dlc);
    BaseType_t task_woken = pdFALSE;
    if (xQueueSendFromISR(self->rx_queue_, &item, &task_woken) != pdTRUE)
      self->rx_dropped_ = self->rx_dropped_ + 1;
    if (task_woken == pdTRUE)
      woken = pdTRUE;
  }
  return woken == pdTRUE;
}

bool Obd2TwaiCan::on_state_change_(twai_node_handle_t, const twai_state_change_event_data_t *edata, void *user_ctx) {
  auto *self = static_cast<Obd2TwaiCan *>(user_ctx);
  self->bus_off_ = edata->new_sta == TWAI_ERROR_BUS_OFF;
  return false;
}

bool Obd2TwaiCan::setup_internal() {
  const uint32_t bitrate = bitrate_for(this->bit_rate_);
  if (bitrate == 0) {
    ESP_LOGE(TAG, "Unsupported bit rate");
    this->mark_failed();
    return false;
  }
  this->rx_queue_ = xQueueCreate(this->rx_queue_len_, sizeof(RxItem));
  if (this->rx_queue_ == nullptr) {
    this->mark_failed();
    return false;
  }

  twai_onchip_node_config_t config = {};
  config.io_cfg.tx = static_cast<gpio_num_t>(this->tx_);
  config.io_cfg.rx = static_cast<gpio_num_t>(this->rx_);
  config.io_cfg.quanta_clk_out = GPIO_NUM_NC;
  config.io_cfg.bus_off_indicator = GPIO_NUM_NC;
  config.bit_timing.bitrate = bitrate;
  config.fail_retry_cnt = 3;  // a frame nobody acknowledges is not retried forever
  config.tx_queue_depth = this->tx_queue_len_;
  config.flags.enable_listen_only = this->mode_ == CAN_MODE_LISTEN_ONLY;

  if (twai_new_node_onchip(&config, &this->node_) != ESP_OK) {
    ESP_LOGE(TAG, "Could not create the TWAI node");
    this->mark_failed();
    return false;
  }
  twai_event_callbacks_t callbacks = {};
  callbacks.on_rx_done = Obd2TwaiCan::on_rx_done_;
  callbacks.on_state_change = Obd2TwaiCan::on_state_change_;
  if (twai_node_register_event_callbacks(this->node_, &callbacks, this) != ESP_OK ||
      twai_node_enable(this->node_) != ESP_OK) {
    ESP_LOGE(TAG, "Could not start the TWAI node");
    this->mark_failed();
    return false;
  }
  return true;
}

canbus::CanEventFlags Obd2TwaiCan::get_events() {
  if (this->node_ == nullptr)
    return {};
  uint8_t events = 0;
  if (this->bus_off_) {
    events |= canbus::CAN_EVENT_BUS_OFF;
    if (!this->recovering_ && twai_node_recover(this->node_) == ESP_OK)
      this->recovering_ = true;
  } else if (this->recovering_) {
    this->recovering_ = false;
  }
  if (this->rx_dropped_ != 0) {
    events |= canbus::CAN_EVENT_RX_QUEUE_FULL;
    this->rx_dropped_ = 0;
  }
  return static_cast<canbus::CanEventFlags>(events);
}

canbus::CanStatus Obd2TwaiCan::get_status() {
  canbus::CanStatus status = {};
  if (this->node_ == nullptr)
    return status;
  twai_node_status_t info;
  twai_node_record_t record;
  if (twai_node_get_info(this->node_, &info, &record) == ESP_OK) {
    status.bus_off = info.state == TWAI_ERROR_BUS_OFF || this->recovering_;
    status.rx_error_counter = info.rx_error_count > 255 ? 255 : static_cast<uint8_t>(info.rx_error_count);
    status.tx_error_counter = info.tx_error_count > 255 ? 255 : static_cast<uint8_t>(info.tx_error_count);
    status.bus_error_count = record.bus_err_num;
  }
  return status;
}

canbus::Error Obd2TwaiCan::send_message(struct canbus::CanFrame *frame) {
  if (this->node_ == nullptr || this->mode_ == CAN_MODE_LISTEN_ONLY)
    return canbus::ERROR_FAIL;
  if (frame->can_data_length_code > canbus::CAN_MAX_DATA_LENGTH)
    return canbus::ERROR_FAILTX;
  twai_frame_t tx = {};
  tx.header.id = frame->can_id;
  tx.header.ide = frame->use_extended_id;
  tx.header.rtr = frame->remote_transmission_request;
  tx.header.dlc = frame->can_data_length_code;
  tx.buffer = frame->data;
  tx.buffer_len = frame->can_data_length_code;
  return twai_node_transmit(this->node_, &tx, TX_ENQUEUE_TIMEOUT_MS) == ESP_OK ? canbus::ERROR_OK
                                                                                : canbus::ERROR_ALLTXBUSY;
}

canbus::Error Obd2TwaiCan::read_message(struct canbus::CanFrame *frame) {
  if (this->rx_queue_ == nullptr)
    return canbus::ERROR_FAIL;
  RxItem item;
  if (xQueueReceive(this->rx_queue_, &item, 0) != pdTRUE)
    return canbus::ERROR_NOMSG;
  frame->can_id = item.id;
  frame->use_extended_id = item.extended;
  frame->remote_transmission_request = item.rtr;
  frame->can_data_length_code = item.dlc;
  std::memcpy(frame->data, item.data, item.dlc);
  return canbus::ERROR_OK;
}

void Obd2TwaiCan::dump_config() {
  ESP_LOGCONFIG(TAG,
                "Obd2TwaiCan:\n"
                "  TX pin: GPIO%d\n"
                "  RX pin: GPIO%d\n"
                "  Mode: %s\n"
                "  Bit rate: %u bit/s",
                this->tx_, this->rx_, this->mode_ == CAN_MODE_LISTEN_ONLY ? "listen only" : "normal",
                static_cast<unsigned>(bitrate_for(this->bit_rate_)));
}

}  // namespace esphome::obd2_twai_can

#endif
