// Host test for the ISO-TP core. Build: g++ -std=c++17 -I<component dir> this.cpp
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <string>
#include <vector>

#include "isotp_core.h"

using namespace esphome::obd2_isotp;

static int failures = 0;
#define CHECK(cond) \
  do { \
    if (!(cond)) { \
      std::printf("FAIL %s:%d: %s\n", __FILE__, __LINE__, #cond); \
      failures++; \
    } \
  } while (0)

static Frame frame(uint32_t id, std::vector<uint8_t> bytes, bool ext = false) {
  Frame f;
  f.id = id;
  f.extended = ext;
  f.dlc = static_cast<uint8_t>(bytes.size());
  for (size_t i = 0; i < bytes.size(); i++)
    f.data[i] = bytes[i];
  return f;
}

static Request req(uint32_t tx, uint32_t rx, uint8_t service, std::vector<uint8_t> pid) {
  Request r;
  r.target.tx_id = tx;
  r.target.rx_id = rx;
  r.target.rx_mask = 0x7FF;
  r.service = service;
  r.pid_len = static_cast<uint8_t>(pid.size());
  for (size_t i = 0; i < pid.size(); i++)
    r.pid[i] = pid[i];
  return r;
}

static void test_single_frame() {
  Transaction t;
  CHECK(t.begin(req(0x7E0, 0x7E8, 0x01, {0x0C}), 0));
  Frame tx;
  CHECK(t.pending_tx(&tx));
  CHECK(tx.id == 0x7E0 && tx.dlc == 8);
  CHECK(tx.data[0] == 0x02 && tx.data[1] == 0x01 && tx.data[2] == 0x0C);
  t.tx_done(true, 1);
  t.on_frame(frame(0x7E8, {0x04, 0x41, 0x0C, 0x09, 0xFC}), 5);
  CHECK(t.state() == TxnState::DONE);
  CHECK(to_hex(t.payload()) == "410C09FC");
}

static void test_multi_frame_from_obdb_elantra_case() {
  // OBDb Hyundai-Elantra test case 2009/commands/7D4.7DC.2101.yaml
  Transaction t;
  CHECK(t.begin(req(0x7D4, 0x7DC, 0x21, {0x01}), 0));
  t.tx_done(true, 1);
  t.on_frame(frame(0x7DC, {0x10, 0x17, 0x61, 0x01, 0x0D, 0xF5, 0x00, 0xFF}), 2);
  CHECK(t.state() == TxnState::SEND_FLOW_CONTROL);
  Frame fc;
  CHECK(t.pending_tx(&fc));
  CHECK(fc.id == 0x7D4);
  CHECK(fc.data[0] == 0x30 && fc.data[1] == 0x00 && fc.data[2] == 0x01);
  t.tx_done(true, 3);
  t.on_frame(frame(0x7DC, {0x21, 0xFF, 0x03, 0x00, 0x00, 0x00, 0x00, 0x00}), 4);
  t.on_frame(frame(0x7DC, {0x22, 0x00, 0x00, 0x15, 0x1A, 0x64, 0x00, 0x00}), 5);
  CHECK(t.state() == TxnState::WAIT_CONSECUTIVE);
  t.on_frame(frame(0x7DC, {0x23, 0x00, 0x00, 0x64, 0x00, 0x00, 0x00, 0x00}), 6);
  CHECK(t.state() == TxnState::DONE);
  CHECK(t.payload().size() == 0x17);
  CHECK(to_hex(t.payload()) == "61010DF500FF" "FF030000000000" "0000151A640000" "000064");
}

static void test_sequence_error_and_timeouts() {
  Transaction t;
  t.begin(req(0x7E0, 0x7E8, 0x22, {0x12, 0x34}), 0);
  t.tx_done(true, 1);
  t.on_frame(frame(0x7E8, {0x10, 0x0A, 0x62, 0x12, 0x34, 1, 2, 3}), 2);
  t.tx_done(true, 3);
  t.on_frame(frame(0x7E8, {0x22, 4, 5, 6, 7, 8, 9, 10}), 4);  // skipped 0x21
  CHECK(t.state() == TxnState::FAILED && t.error() == TxnError::SEQUENCE);

  t.begin(req(0x7E0, 0x7E8, 0x22, {0x12, 0x34}), 100);
  t.tx_done(true, 100);
  t.tick(399);
  CHECK(t.state() == TxnState::WAIT_FIRST);
  t.tick(400);
  CHECK(t.state() == TxnState::FAILED && t.error() == TxnError::TIMEOUT);

  t.begin(req(0x7E0, 0x7E8, 0x22, {0x12, 0x34}), 0);
  t.tx_done(true, 0);
  t.on_frame(frame(0x7E8, {0x10, 0x0A, 0x62, 0x12, 0x34, 1, 2, 3}), 1);
  t.tx_done(true, 2);
  t.tick(2 + CONSECUTIVE_FRAME_TIMEOUT_MS);
  CHECK(t.error() == TxnError::TIMEOUT);
}

static void test_negative_and_pending() {
  Transaction t;
  t.begin(req(0x7E0, 0x7E8, 0x22, {0x12, 0x34}), 0);
  t.tx_done(true, 0);
  t.on_frame(frame(0x7E8, {0x03, 0x7F, 0x22, 0x78}), 10);
  CHECK(t.state() == TxnState::WAIT_FIRST);
  t.tick(2000);  // normal timeout would have expired
  CHECK(t.state() == TxnState::WAIT_FIRST);
  t.on_frame(frame(0x7E8, {0x04, 0x62, 0x12, 0x34, 0xAB}), 2100);
  CHECK(t.state() == TxnState::DONE);

  t.begin(req(0x7E0, 0x7E8, 0x22, {0x12, 0x34}), 0);
  t.tx_done(true, 0);
  t.on_frame(frame(0x7E8, {0x03, 0x7F, 0x22, 0x31}), 10);
  CHECK(t.state() == TxnState::FAILED && t.error() == TxnError::NEGATIVE && t.nrc() == 0x31);

  // negative response for another service is ignored
  t.begin(req(0x7E0, 0x7E8, 0x22, {0x12, 0x34}), 0);
  t.tx_done(true, 0);
  t.on_frame(frame(0x7E8, {0x03, 0x7F, 0x01, 0x31}), 10);
  CHECK(t.state() == TxnState::WAIT_FIRST);
  // a late reply to a different PID is ignored too
  t.on_frame(frame(0x7E8, {0x05, 0x62, 0x99, 0x99, 0xAB}), 11);
  CHECK(t.state() == TxnState::WAIT_FIRST);
  // frames from other IDs are ignored
  t.on_frame(frame(0x7E9, {0x05, 0x62, 0x12, 0x34, 0xAB}), 12);
  CHECK(t.state() == TxnState::WAIT_FIRST);
}

static void test_too_long() {
  Transaction t;
  t.begin(req(0x7E0, 0x7E8, 0x22, {0x12, 0x34}), 0);
  t.tx_done(true, 0);
  t.on_frame(frame(0x7E8, {0x1F, 0xFF, 0x62, 0x12, 0x34, 1, 2, 3}), 1);
  CHECK(t.error() == TxnError::TOO_LONG);
}

static void test_only_read_requests_can_be_built() {
  const uint8_t pid1[1] = {0x01};
  const uint8_t pid2[2] = {0x12, 0x34};
  for (int service = 0; service < 256; service++) {
    const bool expected = service == 0x01 || service == 0x21;
    CHECK(request_allowed(static_cast<uint8_t>(service), pid1, 1) == (expected || (service == 0x09 && false)));
  }
  for (int service = 0; service < 256; service++)
    CHECK(request_allowed(static_cast<uint8_t>(service), pid2, 2) == (service == 0x22));
  const uint8_t vin_did[2] = {0xF1, 0x90};
  CHECK(!request_allowed(0x22, vin_did, 2));
  const uint8_t vin_pid[1] = {0x02};
  const uint8_t other09[1] = {0x04};
  CHECK(request_allowed(0x09, vin_pid, 1));
  CHECK(!request_allowed(0x09, other09, 1));
  CHECK(!request_allowed(0x01, pid2, 2));
  CHECK(!request_allowed(0x22, pid1, 1));
  // forbidden services: clear DTC (04), session (10), reset (11), write (2E/3B), routine (31), actuator (2F)
  for (uint8_t forbidden : {0x04, 0x10, 0x11, 0x14, 0x27, 0x2E, 0x2F, 0x31, 0x34, 0x3B, 0x3E}) {
    Transaction t;
    Request r = req(0x7E0, 0x7E8, forbidden, {0x01});
    CHECK(!t.begin(r, 0));
    CHECK(t.error() == TxnError::REFUSED);
    Frame out;
    CHECK(!t.pending_tx(&out));
    Engine engine;
    CHECK(engine.add_command(r, 1000) == -1);
  }
  Engine engine;
  CHECK(engine.add_command(req(0x7E0, 0x7E8, 0x09, {0x02}), 1000) == -1);
}

static void test_extended_addressing() {
  Transaction t;
  Request r = req(0x6F1, 0x607, 0x22, {0xDD, 0xC0});
  r.target.has_ea = true;
  r.target.ea = 0x07;
  CHECK(t.begin(r, 0));
  Frame tx;
  t.pending_tx(&tx);
  CHECK(tx.data[0] == 0x07 && tx.data[1] == 0x03 && tx.data[2] == 0x22 && tx.data[3] == 0xDD);
  t.tx_done(true, 0);
  t.on_frame(frame(0x607, {0xF1, 0x04, 0x62, 0xDD, 0xC0, 0x12}), 1);
  CHECK(t.state() == TxnState::DONE);
  CHECK(to_hex(t.payload()) == "62DDC012");
}

static void test_29bit_addressing() {
  Transaction t;
  Request r = req(0x17FC0076, 0x17FE0076, 0x22, {0x03, 0x35});
  r.target.extended = true;
  r.target.rx_mask = 0x1FFFFFFF;
  CHECK(t.begin(r, 0));
  Frame tx;
  t.pending_tx(&tx);
  CHECK(tx.extended && tx.id == 0x17FC0076);
  t.tx_done(true, 0);
  t.on_frame(frame(0x17FE0076, {0x05, 0x62, 0x03, 0x35, 0x00, 0x2A}, false), 1);  // wrong ID type: ignored
  CHECK(t.state() == TxnState::WAIT_FIRST);
  t.on_frame(frame(0x17FE0076, {0x05, 0x62, 0x03, 0x35, 0x00, 0x2A}, true), 2);
  CHECK(t.state() == TxnState::DONE);
}

static void test_backoff() {
  CHECK(Engine::backoff_ms(1000, 0) == 1000);
  CHECK(Engine::backoff_ms(1000, 1) == 2000);
  CHECK(Engine::backoff_ms(1000, 3) == 8000);
  CHECK(Engine::backoff_ms(1000, 10) == 60000);
  CHECK(Engine::backoff_ms(1000, 250) == 60000);
  CHECK(Engine::backoff_ms(300000, 5) == 300000);
}

static void test_engine_policy() {
  EngineConfig cfg;
  cfg.min_gap_ms = 25;
  cfg.bus_idle_ms = 1000;
  Engine e(cfg);
  CHECK(e.add_command(req(0x7E0, 0x7E8, 0x01, {0x0C}), 250) == 0);
  CHECK(e.add_command(req(0x7E0, 0x7E8, 0x01, {0x0D}), 1000) == 1);
  uint32_t now = 1000;
  Frame tx;
  // no bus traffic yet: nothing is transmitted
  CHECK(!e.poll_tx(&tx, now));
  CHECK(e.bus_state(now) == BusState::WAITING);
  e.on_frame(frame(0x123, {1, 2, 3}), now);
  CHECK(e.bus_state(now) == BusState::ACTIVE);
  CHECK(e.poll_tx(&tx, now));
  CHECK(tx.data[1] == 0x01 && tx.data[2] == 0x0C);
  e.tx_result(true, now);
  // one request in flight: no second request is produced
  CHECK(!e.poll_tx(&tx, now + 1));
  CHECK(e.in_flight());
  e.on_frame(frame(0x7E8, {0x04, 0x41, 0x0C, 0x09, 0xFC}), now + 5);
  Completed c;
  CHECK(e.take_completed(&c));
  CHECK(c.ok && c.index == 0 && to_hex(c.payload) == "410C09FC");
  // minimum gap between requests
  CHECK(!e.poll_tx(&tx, now + 10));
  CHECK(e.poll_tx(&tx, now + 40));
  CHECK(tx.data[2] == 0x0D);
  e.tx_result(true, now + 40);
  // timeout: failure counted, backoff applied
  CHECK(!e.poll_tx(&tx, now + 40 + 100));
  CHECK(!e.poll_tx(&tx, now + 40 + 299));
  e.on_frame(frame(0x123, {1}), now + 300);
  CHECK(!e.poll_tx(&tx, now + 40 + 300));
  CHECK(e.take_completed(&c));
  CHECK(!c.ok && c.error == TxnError::TIMEOUT && c.index == 1);
  CHECK(e.failures(1) == 1);
  CHECK(e.next_due(1) == now + 40 + 300 + 2000);
  CHECK(e.stats().timeouts == 1);
  // the first command is due again after its own interval, never earlier
  CHECK(e.next_due(0) >= now + 5 + 250);
  // bus goes quiet: transmissions stop
  uint32_t later = now + 5000;
  CHECK(e.bus_state(later) == BusState::IDLE);
  CHECK(!e.poll_tx(&tx, later));
  // bus-off stops transmission and drops a conversation in progress
  e.on_frame(frame(0x123, {1}), later);
  CHECK(e.poll_tx(&tx, later + 30));
  e.tx_result(true, later + 30);
  e.set_bus_off(true);
  CHECK(!e.poll_tx(&tx, later + 31));
  CHECK(!e.in_flight());
  CHECK(e.bus_state(later + 31) == BusState::BUS_OFF);
  e.set_bus_off(false);
}

static void test_tx_failure_backs_off() {
  Engine e;
  e.add_command(req(0x7E0, 0x7E8, 0x01, {0x0C}), 1000);
  Frame tx;
  uint32_t now = 100;
  e.on_frame(frame(0x123, {1}), now);
  CHECK(e.poll_tx(&tx, now));
  e.tx_result(false, now);
  Completed c;
  CHECK(e.take_completed(&c));
  CHECK(!c.ok && c.error == TxnError::TX_FAILED);
  CHECK(e.failures(0) == 1);
  CHECK(e.next_due(0) == now + 2000);
}

static void test_vin_read() {
  Engine e;
  e.enable_vin_read(true);
  uint32_t now = 10;
  Frame tx;
  e.on_frame(frame(0x321, {1}), now);
  CHECK(e.poll_tx(&tx, now));
  CHECK(tx.id == 0x7DF && tx.data[0] == 0x02 && tx.data[1] == 0x09 && tx.data[2] == 0x02);
  e.tx_result(true, now);
  // reply from the engine ECU, multi frame (NODI + 17 chars)
  e.on_frame(frame(0x7E8, {0x10, 0x14, 0x49, 0x02, 0x01, 'W', 'V', 'W'}), now + 5);
  CHECK(e.poll_tx(&tx, now + 6));
  CHECK(tx.id == 0x7E0 && tx.data[0] == 0x30);  // flow control to the physical address
  e.tx_result(true, now + 6);
  e.on_frame(frame(0x7E8, {0x21, 'Z', 'Z', 'Z', '8', 'N', 'Z', '0'}), now + 7);
  e.on_frame(frame(0x7E8, {0x22, '0', '6', '4', '3', '2', '1', '9'}), now + 8);
  Completed c;
  CHECK(e.take_completed(&c));
  CHECK(c.ok && c.is_vin);
  std::string vin;
  CHECK(extract_vin(c.payload, &vin));
  CHECK(vin == "WVWZZZ8NZ00643219");
  CHECK(!e.vin_read_enabled());
}

static void test_vin_extraction_rejects_garbage() {
  std::string vin;
  std::vector<uint8_t> bad = {0x49, 0x02, 0x01};
  for (int i = 0; i < 17; i++)
    bad.push_back(i == 3 ? 'I' : 'A');
  CHECK(!extract_vin(bad, &vin));
  CHECK(!extract_vin({0x49, 0x02}, &vin));
  std::vector<uint8_t> good = {0x49, 0x02, 0x01};
  for (char c : std::string("1M8GDM9AXKP042788"))
    good.push_back(static_cast<uint8_t>(c));
  CHECK(extract_vin(good, &vin) && vin == "1M8GDM9AXKP042788");
}

static void test_vin_attempts_are_capped() {
  Engine e;
  e.enable_vin_read(true);
  uint32_t now = 0;
  Frame tx;
  int sent = 0;
  e.on_frame(frame(0x321, {1}), now);
  for (int i = 0; i < 100; i++) {
    now += 4000;
    e.on_frame(frame(0x321, {1}), now);
    if (e.poll_tx(&tx, now)) {
      sent++;
      e.tx_result(true, now);
      now += 1100;
      e.poll_tx(&tx, now);  // let it time out
    }
  }
  CHECK(sent == VIN_MAX_ATTEMPTS);
}

int main() {
  test_single_frame();
  test_multi_frame_from_obdb_elantra_case();
  test_sequence_error_and_timeouts();
  test_negative_and_pending();
  test_too_long();
  test_only_read_requests_can_be_built();
  test_extended_addressing();
  test_29bit_addressing();
  test_backoff();
  test_engine_policy();
  test_tx_failure_backs_off();
  test_vin_read();
  test_vin_extraction_rejects_garbage();
  test_vin_attempts_are_capped();
  if (failures) {
    std::printf("%d check(s) failed\n", failures);
    return 1;
  }
  std::printf("all ISO-TP core checks passed\n");
  return 0;
}
