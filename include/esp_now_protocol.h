#ifndef __ESP_NOW_PROTOCOL_H__
#define __ESP_NOW_PROTOCOL_H__

#include "global.h"

// ---------- Packet types ----------
enum : uint8_t { MSG_TELEMETRY = 1, MSG_CMD = 2, MSG_ACK = 3 };
enum : uint8_t { ST_OK = 0, ST_FAILSAFE = 1, ST_SENSOR_ERR = 2 /* [hoãn] */ };
enum : uint8_t { RES_APPLIED = 0, RES_INVALID = 1 };            // v0.3: no "stale"

// ---------- Targets (1.4) ----------
enum : uint8_t { TARGET_FAN = 1 };

// ---------- Shared constants ----------
constexpr uint8_t  MAX_NODES           = 2;      // valid node id: 1..MAX_NODES
constexpr uint32_t TELEMETRY_PERIOD_MS = 2000;   // 1.5, 1.13
constexpr uint8_t  CMD_TTL_S           = 6;      // 1.6b: 3 x period
constexpr uint8_t  FAILSAFE_DUTY_PCT   = 50;     // 1.6b, also the boot state
constexpr uint32_t NODE_OFFLINE_MS     = 3 * TELEMETRY_PERIOD_MS;  // 1.7

constexpr float TEMP_MIN = -40.0f, TEMP_MAX = 60.0f;   // 1.11
constexpr float HUM_MIN  =   0.0f, HUM_MAX  = 100.0f;

// ---------- Packets (packed, little-endian on both sides) ----------
typedef struct __attribute__((packed)) {
  uint8_t  type;           // MSG_TELEMETRY
  uint8_t  id;             // node id -> topic site/node<id>/...
  uint32_t reading_id;
  float    temp;           // [hoãn] NAN when sensor_err -> JSON null
  float    hum;
  uint8_t  applied_value;  // %
  uint8_t  state;          // ST_*
} telemetry_pkt_t;

typedef struct __attribute__((packed)) {
  uint8_t  type;           // MSG_CMD
  uint8_t  id;             // destination node
  uint32_t cmd_id;
  uint8_t  target;         // TARGET_*
  uint8_t  value;          // %, absolute value
  uint8_t  ttl_s;
} cmd_pkt_t;

typedef struct __attribute__((packed)) {
  uint8_t  type;           // MSG_ACK
  uint8_t  id;
  uint32_t cmd_id;
  uint8_t  target;         // v0.3
  uint8_t  result;         // RES_*
  uint8_t  applied_value;  // %
  uint8_t  state;          // ST_*
} ack_pkt_t;

// Catch layout drift between the two firmwares at compile time
static_assert(sizeof(telemetry_pkt_t) == 16, "telemetry_pkt_t layout changed");
static_assert(sizeof(cmd_pkt_t)       == 9,  "cmd_pkt_t layout changed");
static_assert(sizeof(ack_pkt_t)       == 10, "ack_pkt_t layout changed");

// ---------- Helpers ----------
inline size_t espnow_expected_len(uint8_t type) {
  switch (type) {
    case MSG_TELEMETRY: return sizeof(telemetry_pkt_t);
    case MSG_CMD:       return sizeof(cmd_pkt_t);
    case MSG_ACK:       return sizeof(ack_pkt_t);
    default:            return 0;
  }
}

inline bool node_id_valid(uint8_t id) { return id >= 1 && id <= MAX_NODES; }

inline bool telemetry_in_range(float t, float h) {
  return t >= TEMP_MIN && t <= TEMP_MAX && h >= HUM_MIN && h <= HUM_MAX;  // NAN fails too
}

inline bool cmd_valid(uint8_t target, uint8_t value, uint8_t ttl_s) {
  return target == TARGET_FAN && value <= 100 && ttl_s > 0;
}

inline const char* state_str(uint8_t s) {
  switch (s) {
    case ST_OK:         return "ok";
    case ST_FAILSAFE:   return "failsafe";
    case ST_SENSOR_ERR: return "sensor_err";
    default:            return "unknown";
  }
}

inline const char* result_str(uint8_t r) {
  switch (r) {
    case RES_APPLIED: return "applied";
    case RES_INVALID: return "invalid";
    default:          return "unknown";
  }
}

#endif