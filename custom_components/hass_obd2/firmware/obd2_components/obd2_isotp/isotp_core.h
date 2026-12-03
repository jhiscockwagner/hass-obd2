// Read-only ISO 15765-2 (ISO-TP) client and request scheduler.
//
// This header has no ESPHome or ESP-IDF dependency so that it can be compiled and
// tested on a host. It never decodes signals: it returns the raw UDS response
// payload (service + 0x40, PID echo, data) and Home Assistant decodes it.
//
// Safety: only OBD-II service 0x01, UDS-style 0x21/0x22 reads, and the VIN read
// (service 0x09, PID 0x02) can be requested. There is no API to send any other
// bytes, and every request is validated again in Transaction::begin().
#pragma once

#include <algorithm>
#include <cstddef>
#include <cstdint>
#include <string>
#include <vector>

namespace esphome {
namespace obd2_isotp {

static constexpr size_t MAX_PAYLOAD = 512;
static constexpr uint32_t PENDING_TIMEOUT_MS = 5000;
static constexpr uint8_t MAX_PENDING_RESPONSES = 20;
static constexpr uint32_t CONSECUTIVE_FRAME_TIMEOUT_MS = 1000;
static constexpr uint32_t BACKOFF_CAP_MS = 60000;
static constexpr uint32_t VIN_RETRY_MS = 3000;
static constexpr uint8_t VIN_MAX_ATTEMPTS = 8;
static constexpr uint32_t FUNCTIONAL_REQUEST_ID = 0x7DF;

struct Frame {
  uint32_t id{0};
  bool extended{false};
  uint8_t dlc{0};
  uint8_t data[8]{};
};

inline int32_t elapsed(uint32_t now, uint32_t then) { return static_cast<int32_t>(now - then); }

// Addressing of one request/response exchange.
struct Target {
  uint32_t tx_id{0};
  uint32_t rx_id{0};
  uint32_t rx_mask{0x1FFFFFFF};
  bool extended{false};  // 29-bit identifiers
  bool has_ea{false};    // extended addressing: first data byte is an address
  uint8_t ea{0};
  bool functional{false};  // request goes to a broadcast ID; replies come from many ECUs

  bool matches(const Frame &f) const {
    return f.extended == this->extended && (f.id & this->rx_mask) == (this->rx_id & this->rx_mask);
  }
  // Flow control goes to the physical ID of the ECU that answered.
  uint32_t flow_control_id(uint32_t reply_id) const {
    if (this->functional && !this->extended)
      return reply_id - 8;
    return this->tx_id;
  }
};

struct Request {
  Target target;
  uint8_t service{0};
  uint8_t pid[2]{};
  uint8_t pid_len{0};
  uint32_t timeout_ms{300};
};

inline bool request_allowed(uint8_t service, const uint8_t *pid, uint8_t pid_len) {
  switch (service) {
    case 0x01:
    case 0x21:
      return pid_len == 1;
    case 0x22:
      // F190 would read the VIN as a DID; the VIN has its own guarded path.
      return pid_len == 2 && !(pid[0] == 0xF1 && pid[1] == 0x90);
    case 0x09:
      return pid_len == 1 && pid[0] == 0x02;
    default:
      return false;
  }
}

enum class TxnState : uint8_t { IDLE, SEND_REQUEST, WAIT_FIRST, SEND_FLOW_CONTROL, WAIT_CONSECUTIVE, DONE, FAILED };
enum class TxnError : uint8_t { NONE, TIMEOUT, NEGATIVE, SEQUENCE, TOO_LONG, MALFORMED, TX_FAILED, REFUSED };

class Transaction {
 public:
  bool begin(const Request &request, uint32_t now) {
    this->reset();
    if (!request_allowed(request.service, request.pid, request.pid_len)) {
      this->state_ = TxnState::FAILED;
      this->error_ = TxnError::REFUSED;
      return false;
    }
    this->request_ = request;
    this->deadline_ = now + request.timeout_ms;
    this->build_request_frame_();
    this->state_ = TxnState::SEND_REQUEST;
    return true;
  }

  bool active() const {
    return this->state_ != TxnState::IDLE && this->state_ != TxnState::DONE && this->state_ != TxnState::FAILED;
  }
  bool finished() const { return this->state_ == TxnState::DONE || this->state_ == TxnState::FAILED; }
  TxnState state() const { return this->state_; }
  TxnError error() const { return this->error_; }
  uint8_t nrc() const { return this->nrc_; }
  const std::vector<uint8_t> &payload() const { return this->payload_; }
  const Request &request() const { return this->request_; }

  // Returns true if a frame must be sent now; call tx_done() with the outcome.
  bool pending_tx(Frame *out) const {
    if (this->state_ == TxnState::SEND_REQUEST || this->state_ == TxnState::SEND_FLOW_CONTROL) {
      *out = this->tx_frame_;
      return true;
    }
    return false;
  }

  void tx_done(bool ok, uint32_t now) {
    if (this->state_ == TxnState::SEND_REQUEST) {
      if (!ok)
        return this->fail_(TxnError::TX_FAILED);
      this->deadline_ = now + this->request_.timeout_ms;
      this->state_ = TxnState::WAIT_FIRST;
    } else if (this->state_ == TxnState::SEND_FLOW_CONTROL) {
      if (!ok)
        return this->fail_(TxnError::TX_FAILED);
      this->deadline_ = now + CONSECUTIVE_FRAME_TIMEOUT_MS;
      this->state_ = TxnState::WAIT_CONSECUTIVE;
    }
  }

  void tick(uint32_t now) {
    if ((this->state_ == TxnState::WAIT_FIRST || this->state_ == TxnState::WAIT_CONSECUTIVE) &&
        elapsed(now, this->deadline_) >= 0) {
      this->fail_(TxnError::TIMEOUT);
    }
  }

  void on_frame(const Frame &f, uint32_t now) {
    if (this->state_ != TxnState::WAIT_FIRST && this->state_ != TxnState::WAIT_CONSECUTIVE)
      return;
    if (!this->request_.target.matches(f))
      return;
    if (this->state_ == TxnState::WAIT_CONSECUTIVE && f.id != this->reply_id_)
      return;
    const uint8_t skip = this->request_.target.has_ea ? 1 : 0;
    if (f.dlc <= skip)
      return;
    const uint8_t *d = f.data + skip;
    const uint8_t len = f.dlc - skip;
    const uint8_t pci = d[0] >> 4;
    if (this->state_ == TxnState::WAIT_FIRST) {
      if (pci == 0x0)
        this->on_single_(f, d, len, now);
      else if (pci == 0x1)
        this->on_first_(f, d, len, now);
    } else if (pci == 0x2) {
      this->on_consecutive_(d, len, now);
    }
  }

  void reset() {
    this->state_ = TxnState::IDLE;
    this->error_ = TxnError::NONE;
    this->nrc_ = 0;
    this->payload_.clear();
    this->expected_ = 0;
    this->next_sn_ = 1;
    this->pending_count_ = 0;
  }

 protected:
  void build_request_frame_() {
    Frame &f = this->tx_frame_;
    f = Frame{};
    const Target &t = this->request_.target;
    f.id = t.tx_id;
    f.extended = t.extended;
    f.dlc = 8;
    uint8_t i = 0;
    for (; i < 8; i++)
      f.data[i] = padding;
    i = 0;
    if (t.has_ea)
      f.data[i++] = t.ea;
    f.data[i++] = static_cast<uint8_t>(1 + this->request_.pid_len);  // single frame PCI + length
    f.data[i++] = this->request_.service;
    for (uint8_t p = 0; p < this->request_.pid_len; p++)
      f.data[i++] = this->request_.pid[p];
  }

  void build_flow_control_frame_(uint32_t reply_id) {
    Frame &f = this->tx_frame_;
    f = Frame{};
    const Target &t = this->request_.target;
    f.id = t.flow_control_id(reply_id);
    f.extended = t.extended;
    f.dlc = 8;
    for (uint8_t i = 0; i < 8; i++)
      f.data[i] = padding;
    uint8_t i = 0;
    if (t.has_ea)
      f.data[i++] = t.ea;
    f.data[i++] = 0x30;  // continue to send
    f.data[i++] = 0x00;  // no block limit
    f.data[i++] = stmin_ms;
  }

  bool echo_matches_(const uint8_t *data, size_t len) const {
    const size_t need = 1 + this->request_.pid_len;
    if (len < need)
      return true;  // not enough bytes yet to tell
    if (data[0] != static_cast<uint8_t>(this->request_.service + 0x40))
      return false;
    for (uint8_t p = 0; p < this->request_.pid_len; p++)
      if (data[1 + p] != this->request_.pid[p])
        return false;
    return true;
  }

  // Handles negative responses; returns true if the message was consumed.
  bool handle_negative_(const uint8_t *data, size_t len, uint32_t now) {
    if (len < 3 || data[0] != 0x7F)
      return false;
    if (data[1] != this->request_.service)
      return true;  // negative response to some other request: ignore
    if (data[2] == 0x78) {  // response pending: the ECU needs more time
      if (++this->pending_count_ > MAX_PENDING_RESPONSES)
        this->fail_(TxnError::TIMEOUT);
      else
        this->deadline_ = now + PENDING_TIMEOUT_MS;
      return true;
    }
    this->nrc_ = data[2];
    this->fail_(TxnError::NEGATIVE);
    return true;
  }

  void on_single_(const Frame &, const uint8_t *d, uint8_t len, uint32_t now) {
    const uint8_t n = d[0] & 0x0F;
    if (n == 0 || n > len - 1)
      return;  // malformed; keep waiting for a valid frame
    if (this->handle_negative_(d + 1, n, now))
      return;
    if (n < 1 + this->request_.pid_len || !this->echo_matches_(d + 1, n))
      return;
    this->payload_.assign(d + 1, d + 1 + n);
    this->state_ = TxnState::DONE;
  }

  void on_first_(const Frame &f, const uint8_t *d, uint8_t len, uint32_t now) {
    if (len < 3)
      return;
    const size_t total = (static_cast<size_t>(d[0] & 0x0F) << 8) | d[1];
    if (total < 8)
      return;
    if (!this->echo_matches_(d + 2, len - 2))
      return;
    if (total > MAX_PAYLOAD) {
      this->fail_(TxnError::TOO_LONG);
      return;
    }
    this->expected_ = total;
    this->payload_.assign(d + 2, d + len);
    this->next_sn_ = 1;
    this->reply_id_ = f.id;
    this->build_flow_control_frame_(f.id);
    this->state_ = TxnState::SEND_FLOW_CONTROL;
    this->deadline_ = now + CONSECUTIVE_FRAME_TIMEOUT_MS;
  }

  void on_consecutive_(const uint8_t *d, uint8_t len, uint32_t now) {
    if ((d[0] & 0x0F) != this->next_sn_) {
      this->fail_(TxnError::SEQUENCE);
      return;
    }
    this->next_sn_ = (this->next_sn_ + 1) & 0x0F;
    const size_t remaining = this->expected_ - this->payload_.size();
    const size_t take = std::min<size_t>(remaining, len - 1);
    this->payload_.insert(this->payload_.end(), d + 1, d + 1 + take);
    if (this->payload_.size() >= this->expected_)
      this->state_ = TxnState::DONE;
    else
      this->deadline_ = now + CONSECUTIVE_FRAME_TIMEOUT_MS;
  }

  void fail_(TxnError error) {
    this->error_ = error;
    this->state_ = TxnState::FAILED;
  }

  Request request_;
  TxnState state_{TxnState::IDLE};
  TxnError error_{TxnError::NONE};
  uint8_t nrc_{0};
  std::vector<uint8_t> payload_;
  size_t expected_{0};
  uint8_t next_sn_{1};
  uint8_t pending_count_{0};
  uint32_t reply_id_{0};
  uint32_t deadline_{0};
  Frame tx_frame_;

 public:
  uint8_t padding{0x00};
  uint8_t stmin_ms{1};
};

struct EngineConfig {
  uint32_t min_gap_ms{25};
  uint32_t bus_idle_ms{15000};
  bool require_bus_activity{true};
  uint8_t padding{0x00};
  uint8_t stmin_ms{1};
};

struct Completed {
  size_t index{0};
  bool is_vin{false};
  bool ok{false};
  TxnError error{TxnError::NONE};
  uint8_t nrc{0};
  std::vector<uint8_t> payload;
};

enum class BusState : uint8_t { WAITING, ACTIVE, IDLE, BUS_OFF };

struct Stats {
  uint32_t requests{0};
  uint32_t ok{0};
  uint32_t errors{0};
  uint32_t timeouts{0};
};

// Chooses what to send and when. One request is in flight at any time.
class Engine {
 public:
  explicit Engine(const EngineConfig &config = EngineConfig{}) { this->configure(config); }

  void configure(const EngineConfig &config) {
    this->config_ = config;
    this->txn_.padding = config.padding;
    this->txn_.stmin_ms = config.stmin_ms;
  }

  // Returns the command index, or -1 if the request is refused.
  int add_command(const Request &request, uint32_t interval_ms) {
    if (!request_allowed(request.service, request.pid, request.pid_len) || request.service == 0x09)
      return -1;
    Entry e;
    e.request = request;
    e.interval_ms = std::max<uint32_t>(interval_ms, 100);
    this->entries_.push_back(e);
    return static_cast<int>(this->entries_.size() - 1);
  }

  void enable_vin_read(bool enable) {
    this->vin_enabled_ = enable;
    this->vin_attempts_ = 0;
    this->vin_next_ = 0;
  }
  bool vin_read_enabled() const { return this->vin_enabled_; }

  void set_bus_off(bool bus_off) { this->bus_off_ = bus_off; }
  void stop() { this->stopped_ = true; }
  void resume() { this->stopped_ = false; }

  void on_frame(const Frame &f, uint32_t now) {
    this->last_rx_ = now;
    this->seen_rx_ = true;
    this->txn_.on_frame(f, now);
    this->collect_(now);
  }

  BusState bus_state(uint32_t now) const {
    if (this->bus_off_)
      return BusState::BUS_OFF;
    if (!this->seen_rx_)
      return BusState::WAITING;
    return elapsed(now, this->last_rx_) > static_cast<int32_t>(this->config_.bus_idle_ms) ? BusState::IDLE
                                                                                         : BusState::ACTIVE;
  }

  // Returns true if the caller must transmit *out now; then call tx_result().
  bool poll_tx(Frame *out, uint32_t now) {
    this->txn_.tick(now);
    this->collect_(now);
    if (this->bus_off_ || this->stopped_) {
      if (this->txn_.active()) {
        this->txn_.reset();  // never keep a conversation open on a dead bus
      }
      return false;
    }
    if (this->txn_.pending_tx(out))
      return true;
    if (this->txn_.active())
      return false;
    if (this->config_.require_bus_activity && this->bus_state(now) != BusState::ACTIVE)
      return false;
    if (this->seen_end_ && elapsed(now, this->last_end_) < static_cast<int32_t>(this->config_.min_gap_ms))
      return false;
    if (!this->start_next_(now))
      return false;
    return this->txn_.pending_tx(out);
  }

  void tx_result(bool ok, uint32_t now) {
    if (ok)
      this->stats_.requests += this->txn_.state() == TxnState::SEND_REQUEST ? 1 : 0;
    this->txn_.tx_done(ok, now);
    this->collect_(now);
  }

  bool take_completed(Completed *out) {
    if (this->completed_.empty())
      return false;
    *out = std::move(this->completed_.front());
    this->completed_.erase(this->completed_.begin());
    return true;
  }

  const Stats &stats() const { return this->stats_; }
  size_t command_count() const { return this->entries_.size(); }
  bool in_flight() const { return this->txn_.active(); }
  uint32_t next_due(size_t index) const { return this->entries_[index].next_due; }
  uint8_t failures(size_t index) const { return this->entries_[index].failures; }

  // Backoff after consecutive failures: interval doubles up to 60 s (never below
  // the OBDb interval).
  static uint32_t backoff_ms(uint32_t interval_ms, uint8_t failures) {
    uint64_t wait = interval_ms;
    for (uint8_t i = 0; i < failures && wait < BACKOFF_CAP_MS; i++)
      wait *= 2;
    return static_cast<uint32_t>(std::max<uint64_t>(interval_ms, std::min<uint64_t>(wait, BACKOFF_CAP_MS)));
  }

 protected:
  struct Entry {
    Request request;
    uint32_t interval_ms{1000};
    uint32_t next_due{0};
    uint8_t failures{0};
  };

  bool start_next_(uint32_t now) {
    if (this->vin_enabled_ && this->vin_attempts_ < VIN_MAX_ATTEMPTS && elapsed(now, this->vin_next_) >= 0) {
      Request r;
      r.service = 0x09;
      r.pid[0] = 0x02;
      r.pid_len = 1;
      r.timeout_ms = 1000;
      r.target.extended = false;
      // Alternate the functional broadcast and the engine ECU's physical address.
      if (this->vin_attempts_ % 2 == 0) {
        r.target.tx_id = FUNCTIONAL_REQUEST_ID;
        r.target.rx_id = 0x7E8;
        r.target.rx_mask = 0x7F8;
        r.target.functional = true;
      } else {
        r.target.tx_id = 0x7E0;
        r.target.rx_id = 0x7E8;
        r.target.rx_mask = 0x7FF;
      }
      this->vin_attempts_++;
      this->vin_next_ = now + VIN_RETRY_MS;
      this->current_ = -2;
      return this->txn_.begin(r, now);
    }
    int best = -1;
    for (size_t i = 0; i < this->entries_.size(); i++) {
      const Entry &e = this->entries_[i];
      if (elapsed(now, e.next_due) < 0)
        continue;
      if (best < 0 || elapsed(this->entries_[best].next_due, e.next_due) > 0)
        best = static_cast<int>(i);
    }
    if (best < 0)
      return false;
    this->current_ = best;
    return this->txn_.begin(this->entries_[best].request, now);
  }

  void collect_(uint32_t now) {
    if (!this->txn_.finished())
      return;
    Completed c;
    c.is_vin = this->current_ == -2;
    c.index = c.is_vin ? 0 : static_cast<size_t>(this->current_);
    c.ok = this->txn_.state() == TxnState::DONE;
    c.error = this->txn_.error();
    c.nrc = this->txn_.nrc();
    if (c.ok)
      c.payload = this->txn_.payload();
    if (c.ok)
      this->stats_.ok++;
    else if (c.error != TxnError::REFUSED) {
      this->stats_.errors++;
      if (c.error == TxnError::TIMEOUT)
        this->stats_.timeouts++;
    }
    if (!c.is_vin && this->current_ >= 0) {
      Entry &e = this->entries_[this->current_];
      e.failures = c.ok ? 0 : static_cast<uint8_t>(std::min(e.failures + 1, 250));
      e.next_due = now + (c.ok ? e.interval_ms : backoff_ms(e.interval_ms, e.failures));
    }
    if (c.is_vin && c.ok)
      this->vin_enabled_ = false;
    this->last_end_ = now;
    this->seen_end_ = true;
    this->txn_.reset();
    this->completed_.push_back(std::move(c));
  }

  EngineConfig config_;
  Transaction txn_;
  std::vector<Entry> entries_;
  std::vector<Completed> completed_;
  Stats stats_;
  int current_{-1};
  bool vin_enabled_{false};
  uint8_t vin_attempts_{0};
  uint32_t vin_next_{0};
  uint32_t last_rx_{0};
  bool seen_rx_{false};
  uint32_t last_end_{0};
  bool seen_end_{false};
  bool bus_off_{false};
  bool stopped_{false};
};

// Extracts the 17 character VIN from a Mode 09 PID 02 response payload.
inline bool extract_vin(const std::vector<uint8_t> &payload, std::string *vin) {
  if (payload.size() < 3 + 17 || payload[0] != 0x49 || payload[1] != 0x02)
    return false;
  std::string candidate;
  for (size_t i = payload.size() - 17; i < payload.size(); i++) {
    const char c = static_cast<char>(payload[i]);
    const bool valid = (c >= '0' && c <= '9') || (c >= 'A' && c <= 'Z');
    if (!valid || c == 'I' || c == 'O' || c == 'Q')
      return false;
    candidate.push_back(c);
  }
  *vin = candidate;
  return true;
}

inline std::string to_hex(const std::vector<uint8_t> &bytes) {
  static const char *digits = "0123456789ABCDEF";
  std::string out;
  out.reserve(bytes.size() * 2);
  for (uint8_t b : bytes) {
    out.push_back(digits[b >> 4]);
    out.push_back(digits[b & 0x0F]);
  }
  return out;
}

}  // namespace obd2_isotp
}  // namespace esphome
