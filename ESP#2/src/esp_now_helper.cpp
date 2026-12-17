// esp_now_helper.cpp — hub (ESP#2) side, mqtt_contract v0.3
#include "esp_now_helper.h"

QueueHandle_t xEspNowRxQueue = NULL;

typedef struct {
  uint8_t         mac[6];
  bool            macKnown;
  bool            everSeen;
  bool            online;       // last state reported via espnowPollNodeStatus
  uint32_t        lastSeenMs;
  bool            hasTelemetry;
  telemetry_pkt_t lastTel;
} node_entry_t;

static node_entry_t nodes[MAX_NODES + 1];   // index = node id, [0] unused
static portMUX_TYPE espNowMux = portMUX_INITIALIZER_UNLOCKED;
static volatile int8_t s_lastCmdDelivery = -1;  // -1: none, 0: fail, 1: ok

void readMacAddress() {
  esp_err_t ret = esp_wifi_get_mac(WIFI_IF_STA, baseMac);
  if (ret == ESP_OK) {
    Serial.printf("%02x:%02x:%02x:%02x:%02x:%02x\n",
                  baseMac[0], baseMac[1], baseMac[2],
                  baseMac[3], baseMac[4], baseMac[5]);
  } else {
    Serial.println("Failed to read MAC address");
  }
}

// ---------- Callbacks (WiFi task: keep short, no Serial/mutex blocking) ----------
static void OnDataSent(const uint8_t *mac_addr, esp_now_send_status_t status) {
  s_lastCmdDelivery = (status == ESP_NOW_SEND_SUCCESS) ? 1 : 0;
}

void espnowLogPendingDelivery() {
  int8_t st = s_lastCmdDelivery;
  if (st < 0) return;
  s_lastCmdDelivery = -1;
  Serial.printf("[ESP-NOW] CMD delivery: %s\n",
                st == 1 ? "OK" : "FAIL (node off-channel or off)");
}

static void OnDataRecv(const esp_now_recv_info_t *info, const uint8_t *data, int len) {
  if (len < 2) return;

  uint8_t type = data[0];
  uint8_t id   = data[1];
  if (!node_id_valid(id)) return;
  if (type != MSG_TELEMETRY && type != MSG_ACK) return;   // hub never receives CMD
  if ((size_t)len != espnow_expected_len(type)) return;

  hub_event_t ev;
  ev.type = type;

  // Any valid packet proves the node is alive and gives us its MAC for CMDs
  portENTER_CRITICAL(&espNowMux);
  memcpy(nodes[id].mac, info->src_addr, 6);
  nodes[id].macKnown   = true;
  nodes[id].everSeen   = true;
  nodes[id].lastSeenMs = millis();
  portEXIT_CRITICAL(&espNowMux);

  if (type == MSG_TELEMETRY) {
    memcpy(&ev.tel, data, sizeof(telemetry_pkt_t));
    if (!telemetry_in_range(ev.tel.temp, ev.tel.hum)) return;   // 1.11: drop, don't publish

    portENTER_CRITICAL(&espNowMux);
    nodes[id].lastTel      = ev.tel;
    nodes[id].hasTelemetry = true;
    portEXIT_CRITICAL(&espNowMux);

    xQueueSendToBack(xEspNowRxQueue, &ev, 0);    // queue full -> drop, next one comes in 2 s
  } else {
    memcpy(&ev.ack, data, sizeof(ack_pkt_t));
    xQueueSendToFront(xEspNowRxQueue, &ev, 0);   // ACK goes before pending telemetry (1.8)
  }
}

void initEspNow() {
  if (xEspNowRxQueue == NULL) {
    xEspNowRxQueue = xQueueCreate(16, sizeof(hub_event_t));
  }
  if (esp_now_init() != ESP_OK) {
    Serial.println("[ESP-NOW] Error initializing ESP-NOW");
    return;
  }
  esp_now_register_recv_cb(OnDataRecv);
  esp_now_register_send_cb(esp_now_send_cb_t(OnDataSent));
  Serial.println("[ESP-NOW] Hub initialized");
}

// ---------- Downlink ----------
esp_err_t espnowSendCmd(const cmd_pkt_t &cmd) {
  if (!node_id_valid(cmd.id)) {
    Serial.printf("[ESP-NOW] CMD dropped: bad node id %u\n", cmd.id);
    return ESP_ERR_INVALID_ARG;
  }

  uint8_t mac[6];
  bool known;
  portENTER_CRITICAL(&espNowMux);
  known = nodes[cmd.id].macKnown;
  memcpy(mac, nodes[cmd.id].mac, 6);
  portEXIT_CRITICAL(&espNowMux);

  if (!known) {
    Serial.printf("[ESP-NOW] CMD dropped: node%u MAC unknown (no packet received yet)\n", cmd.id);
    return ESP_ERR_NOT_FOUND;
  }

  if (!esp_now_is_peer_exist(mac)) {
    esp_now_peer_info_t peer = {};
    memcpy(peer.peer_addr, mac, 6);
    peer.channel = 0;              // 0 = current radio channel
    peer.ifidx   = WIFI_IF_STA;
    peer.encrypt = false;
    esp_err_t err = esp_now_add_peer(&peer);
    if (err != ESP_OK) {
      Serial.printf("[ESP-NOW] add_peer failed: %s\n", esp_err_to_name(err));
      return err;
    }
  }

  cmd_pkt_t out = cmd;
  out.type = MSG_CMD;
  esp_err_t err = esp_now_send(mac, reinterpret_cast<const uint8_t *>(&out), sizeof(out));
  Serial.printf("[ESP-NOW] CMD node%u cmd_id=%lu value=%u -> %s\n",
                out.id, (unsigned long)out.cmd_id, out.value, esp_err_to_name(err));
  return err;
}

// ---------- Status ----------
void espnowPollNodeStatus(void (*onChange)(uint8_t id, bool online)) {
  uint32_t now = millis();
  for (uint8_t id = 1; id <= MAX_NODES; id++) {
    bool changed = false, online = false;

    portENTER_CRITICAL(&espNowMux);
    if (nodes[id].everSeen) {
      online = (now - nodes[id].lastSeenMs) < NODE_OFFLINE_MS;
      if (online != nodes[id].online) {
        nodes[id].online = online;
        changed = true;
      }
    }
    portEXIT_CRITICAL(&espNowMux);

    if (changed && onChange) onChange(id, online);
  }
}

bool getNodeSnapshot(uint8_t id, telemetry_pkt_t &dest, bool &online) {
  if (!node_id_valid(id)) return false;
  bool has;
  portENTER_CRITICAL(&espNowMux);
  has = nodes[id].hasTelemetry;
  if (has) dest = nodes[id].lastTel;
  online = nodes[id].online;
  portEXIT_CRITICAL(&espNowMux);
  return has;
}

// ---------- JSON ----------
static double round1(float x) { return round((double)x * 10.0) / 10.0; }   // 29.4, not 29.399999

String telemetryToJson(const telemetry_pkt_t &t) {
  JSONVar j;
  j["reading_id"]    = (unsigned long)t.reading_id;
  j["temperature"]   = round1(t.temp);
  j["humidity"]      = round1(t.hum);
  j["applied_value"] = (int)t.applied_value;
  j["state"]         = state_str(t.state);
  return JSON.stringify(j);
}

String ackToJson(const ack_pkt_t &a) {
  JSONVar j;
  j["cmd_id"]        = (unsigned long)a.cmd_id;
  j["target"]        = (int)a.target;
  j["result"]        = result_str(a.result);
  j["applied_value"] = (int)a.applied_value;
  j["state"]         = state_str(a.state);
  return JSON.stringify(j);
}

static double invalidGuard(double v) {
  return (v < 0 || v > 255 || v != floor(v)) ? 255 : v;  // 255 > 100 → node answers invalid
}

bool cmdFromJson(uint8_t nodeId, const String &payload, cmd_pkt_t &out) {
  JSONVar j = JSON.parse(payload);
  if (JSON.typeof(j) != "object") return false;
  const char *keys[] = {"cmd_id", "target", "value", "ttl_s"};
  for (const char *k : keys) {
    if (JSON.typeof(j[k]) != "number") return false;
  }
  // Range is checked by the node (ACK result=invalid), hub only forwards (contract §1)
  out.type   = MSG_CMD;
  out.id     = nodeId;
  out.cmd_id = (uint32_t)(double)j["cmd_id"];
  out.target = (uint8_t)(int)j["target"];
  out.value  = (uint8_t)invalidGuard((double)j["value"]);
  out.ttl_s  = (uint8_t)invalidGuard((double)j["ttl_s"]);
  if (out.ttl_s == 255) out.ttl_s = 0;  // ttl 0 → node answers invalid
  return true;
}