// esp_now_helper.h — hub (ESP#2) side, mqtt_contract v0.3
#ifndef __ESP_NOW_HELPER_H__
#define __ESP_NOW_HELPER_H__

#include <esp_now.h>
#include <Arduino_JSON.h>
#include "global.h"
#include "esp_now_protocol.h"

// One received packet, handed from the ESP-NOW callback to the MQTT task
typedef struct {
  uint8_t type;                 // MSG_TELEMETRY or MSG_ACK
  union {
    telemetry_pkt_t tel;
    ack_pkt_t       ack;
  };
} hub_event_t;

extern QueueHandle_t xEspNowRxQueue;   // ACKs are pushed to the front (1.8)

void readMacAddress();
void initEspNow();

// Forward one CMD to its node. Stateless: no dedup, no retry (contract §1, §6).
esp_err_t espnowSendCmd(const cmd_pkt_t &cmd);

// In kết quả MAC-level delivery của CMD từ ngữ cảnh task (tránh gọi Serial trong WiFi callback)
void espnowLogPendingDelivery();

// Call periodically (e.g. every 500 ms) from the MQTT task.
// Invokes onChange(id, online) only when a node's online state flips (1.7).
void espnowPollNodeStatus(void (*onChange)(uint8_t id, bool online));

// Latest telemetry for the local web page. Returns false if never received.
bool getNodeSnapshot(uint8_t id, telemetry_pkt_t &dest, bool &online);

// ---------- JSON <-> packet (contract §4, §7), snake_case keys ----------
String telemetryToJson(const telemetry_pkt_t &t);
String ackToJson(const ack_pkt_t &a);
// Parses site/node<id>/cmd payload. Returns false if a key is missing or not a number.
bool   cmdFromJson(uint8_t nodeId, const String &payload, cmd_pkt_t &out);

#endif