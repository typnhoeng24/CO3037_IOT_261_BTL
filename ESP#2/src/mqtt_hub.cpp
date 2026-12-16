#include "mqtt_hub.h"
#include "mainserver.h"

static WiFiClient espWifiClient;
static PubSubClient mqttClient(espWifiClient);

// Bản sao cấu hình riêng cho internet_task để con trỏ host truyền vào PubSubClient luôn hợp lệ
static HubConfig activeCfg;
static bool cfgLoaded = false;

static unsigned long lastReconnectAttemptMs = 0;
static unsigned long lastStatusPollMs = 0;
static volatile bool g_mqttConnected = false;
static volatile int g_mqttState = -1;

// Chế độ giả lập node1 (chỉ dùng khi bật sim_node1 và chưa có gói ESP-NOW thật nào từ node1)
static uint8_t simAppliedValue = FAILSAFE_DUTY_PCT;
static uint8_t simState = ST_FAILSAFE;
static unsigned long simLeaseUntilMs = 0;
static unsigned long lastSimMs = 0;
static uint32_t simReadingId = 0;
static float simLastTemp = 29.5f;
static float simLastHum = 68.0f;
static bool simOnlinePublished = false;

static int parseNodeNum(const String &nodeId) {
  if (!nodeId.startsWith("node") || nodeId.length() <= 4) {
    return -1;
  }
  String numPart = nodeId.substring(4);
  for (unsigned int i = 0; i < numPart.length(); i++) {
    if (!isDigit(numPart[i])) {
      return -1;
    }
  }
  int num = numPart.toInt();
  return node_id_valid((uint8_t)num) ? num : -1;
}

static void publishNodeStatus(uint8_t nodeId, bool online) {
  if (!mqttClient.connected()) {
    return;
  }
  char topic[48];
  snprintf(topic, sizeof(topic), "site/node%u/status", nodeId);
  const char *payload = online ? "online" : "offline";
  bool ok = mqttClient.publish(topic, payload, true);
  Serial.printf("[MQTT] STATUS %s -> %s (%s)\n", topic, payload, ok ? "OK" : "FAIL");
}

static void onNodeStatusChange(uint8_t id, bool online) {
  publishNodeStatus(id, online);
}

static void updateSimLease() {
  if (simState == ST_OK && (long)(millis() - simLeaseUntilMs) > 0) {
    simState = ST_FAILSAFE;
    simAppliedValue = FAILSAFE_DUTY_PCT;
    digitalWrite(LED1_PIN, simAppliedValue > 0 ? HIGH : LOW);
    Serial.printf("[HUB-SIM] Lease het han -> failsafe (%u%%)\n", simAppliedValue);
  }
}

static void onMqttMessage(char *topic, byte *payload, unsigned int length) {
  String topicStr(topic);
  String body;
  body.reserve(length + 1);
  for (unsigned int i = 0; i < length; i++) {
    body += (char)payload[i];
  }

  Serial.printf("[MQTT] RX %s : %s\n", topic, body.c_str());

  // Topic dạng: site/<node_id>/cmd
  if (!topicStr.startsWith("site/") || !topicStr.endsWith("/cmd")) {
    return;
  }
  String nodeIdStr = topicStr.substring(5, topicStr.length() - 4);
  int nodeNum = parseNodeNum(nodeIdStr);
  if (nodeNum < 1) {
    Serial.printf("[MQTT] Bo qua node_id khong hop le: %s\n", nodeIdStr.c_str());
    return;
  }

  cmd_pkt_t cmd = {};
  if (!cmdFromJson((uint8_t)nodeNum, body, cmd)) {
    Serial.println("[MQTT] Loi parse JSON lenh cmd");
    return;
  }

  telemetry_pkt_t snap = {};
  bool nodeOnline = false;
  bool hasRealNode = getNodeSnapshot((uint8_t)nodeNum, snap, nodeOnline);

  // Nếu đã có node thật (hoặc tắt giả lập) -> chuyển tiếp trực tiếp qua ESP-NOW của B (stateless)
  if (hasRealNode || !(nodeNum == 1 && activeCfg.sim_node1)) {
    espnowSendCmd(cmd);
    return;
  }

  // Chế độ giả lập node1: xử lý lệnh + gia hạn lease cục bộ và trả ACK chuẩn v0.3
  updateSimLease();
  ack_pkt_t ack = {};
  ack.type = MSG_ACK;
  ack.id = 1;
  ack.cmd_id = cmd.cmd_id;
  ack.target = cmd.target;

  if (cmd_valid(cmd.target, cmd.value, cmd.ttl_s)) {
    simAppliedValue = cmd.value;
    simState = ST_OK;
    simLeaseUntilMs = millis() + (unsigned long)cmd.ttl_s * 1000UL;
    digitalWrite(LED1_PIN, cmd.value > 0 ? HIGH : LOW);
    ack.result = RES_APPLIED;
  } else {
    ack.result = RES_INVALID;
  }
  ack.applied_value = simAppliedValue;
  ack.state = simState;

  String ackJson = ackToJson(ack);
  bool ok = mqttClient.publish("site/node1/ack", ackJson.c_str());
  Serial.printf("[MQTT-SIM] ACK site/node1/ack : %s (%s)\n", ackJson.c_str(), ok ? "OK" : "FAIL");
}

static bool connectMqtt() {
  Serial.printf(
      "[MQTT] Dang ket noi %s:%u (client='%s', user='%s') ...\n",
      activeCfg.mqtt_host,
      activeCfg.mqtt_port,
      activeCfg.mqtt_client_id,
      activeCfg.mqtt_user);

  const char *willTopic = "site/hub/status";
  const char *willMessage = "offline";
  const uint8_t willQos = 1;
  const bool willRetain = true;

  bool connected = false;
  if (strlen(activeCfg.mqtt_user) > 0) {
    connected = mqttClient.connect(
        activeCfg.mqtt_client_id,
        activeCfg.mqtt_user,
        activeCfg.mqtt_pass,
        willTopic,
        willQos,
        willRetain,
        willMessage);
  } else {
    connected = mqttClient.connect(
        activeCfg.mqtt_client_id,
        willTopic,
        willQos,
        willRetain,
        willMessage);
  }

  g_mqttState = mqttClient.state();
  g_mqttConnected = connected;

  if (!connected) {
    Serial.printf("[MQTT] Ket noi that bai, rc=%d\n", g_mqttState);
    return false;
  }

  Serial.printf("[MQTT] Da ket noi broker! Wi-Fi channel=%ld\n", (long)WiFi.channel());
  mqttClient.publish("site/hub/status", "online", true);
  mqttClient.subscribe("site/+/cmd", 1);

  // Đồng bộ lại trạng thái online/offline hiện tại của các node đã biết sau khi (re)connect
  espnowPollNodeStatus(NULL);
  for (uint8_t id = 1; id <= MAX_NODES; id++) {
    telemetry_pkt_t tel = {};
    bool online = false;
    if (getNodeSnapshot(id, tel, online)) {
      publishNodeStatus(id, online);
    }
  }
  simOnlinePublished = false;
  return true;
}

static void drainEspNowQueue() {
  if (xEspNowRxQueue == NULL) {
    return;
  }

  hub_event_t ev;
  while (xQueueReceive(xEspNowRxQueue, &ev, 0) == pdTRUE) {
    char topic[48];
    if (ev.type == MSG_ACK) {
      snprintf(topic, sizeof(topic), "site/node%u/ack", ev.ack.id);
      String json = ackToJson(ev.ack);
      bool ok = mqttClient.publish(topic, json.c_str());
      Serial.printf("[MQTT] ACK %s : %s (%s)\n", topic, json.c_str(), ok ? "OK" : "FAIL");
    } else if (ev.type == MSG_TELEMETRY) {
      snprintf(topic, sizeof(topic), "site/node%u/telemetry", ev.tel.id);
      String json = telemetryToJson(ev.tel);
      bool ok = mqttClient.publish(topic, json.c_str());
      Serial.printf("[MQTT] TX %s : %s (%s)\n", topic, json.c_str(), ok ? "OK" : "FAIL");
    }
  }
}

static void handleSimulationIfEnabled() {
  telemetry_pkt_t snap = {};
  bool node1Online = false;
  bool hasRealNode1 = getNodeSnapshot(1, snap, node1Online);

  if (activeCfg.sim_node1 && !hasRealNode1) {
    if (!simOnlinePublished) {
      publishNodeStatus(1, true);
      simOnlinePublished = true;
    }

    unsigned long nowMs = millis();
    if (nowMs - lastSimMs >= TELEMETRY_PERIOD_MS) {
      lastSimMs = nowMs;
      simReadingId++;
      simLastTemp = 29.5f + (simReadingId % 5) * 0.4f;
      simLastHum = 68.0f + (simReadingId % 4) * 1.0f;

      telemetry_pkt_t pkt = {};
      pkt.type = MSG_TELEMETRY;
      pkt.id = 1;
      pkt.reading_id = simReadingId;
      pkt.temp = simLastTemp;
      pkt.hum = simLastHum;
      pkt.applied_value = simAppliedValue;
      pkt.state = simState;

      String json = telemetryToJson(pkt);
      if (mqttClient.publish("site/node1/telemetry", json.c_str())) {
        Serial.printf("[MQTT-SIM] TX site/node1/telemetry : %s\n", json.c_str());
      }
    }
  } else if (!activeCfg.sim_node1 && !hasRealNode1 && simOnlinePublished) {
    publishNodeStatus(1, false);
    simOnlinePublished = false;
  }
}

static void reloadMqttConfigIfDirty() {
  if (!cfgLoaded || config_consume_mqtt_dirty()) {
    bool prevSim = cfgLoaded ? activeCfg.sim_node1 : false;
    config_get(activeCfg);
    cfgLoaded = true;

    if (mqttClient.connected()) {
      telemetry_pkt_t snap = {};
      bool online = false;
      bool hasRealNode1 = getNodeSnapshot(1, snap, online);
      if (prevSim && !activeCfg.sim_node1 && !hasRealNode1 && simOnlinePublished) {
        publishNodeStatus(1, false);
        simOnlinePublished = false;
      }
      mqttClient.disconnect();
      g_mqttConnected = false;
    }

    mqttClient.setServer(activeCfg.mqtt_host, activeCfg.mqtt_port);
    lastReconnectAttemptMs = 0;  // Kết nối lại ngay với broker mới
    Serial.printf(
        "[MQTT] Ap dung cau hinh moi: %s:%u (user='%s', sim_node1=%d)\n",
        activeCfg.mqtt_host,
        activeCfg.mqtt_port,
        activeCfg.mqtt_user,
        activeCfg.sim_node1 ? 1 : 0);
  }
}

void mqtt_hub_init() {
  mqttClient.setBufferSize(512);
  mqttClient.setKeepAlive(30);
  mqttClient.setCallback(onMqttMessage);
  reloadMqttConfigIfDirty();
}

void mqtt_hub_loop() {
  reloadMqttConfigIfDirty();
  updateSimLease();

  unsigned long now = millis();
  if (WiFi.status() != WL_CONNECTED) {
    g_mqttConnected = false;
    if (now - lastStatusPollMs >= 250) {
      lastStatusPollMs = now;
      espnowPollNodeStatus(NULL);
    }
    return;
  }

  if (!mqttClient.connected()) {
    g_mqttConnected = false;
    g_mqttState = mqttClient.state();
    if (now - lastStatusPollMs >= 250) {
      lastStatusPollMs = now;
      espnowPollNodeStatus(NULL);
    }
    if (lastReconnectAttemptMs == 0 || (now - lastReconnectAttemptMs >= 3000)) {
      lastReconnectAttemptMs = now;
      connectMqtt();
    }
    return;
  }

  g_mqttConnected = true;
  g_mqttState = mqttClient.state();
  mqttClient.loop();
  // Xả tối đa 8 gói MQTT đến trong cùng chu kỳ để lệnh CMD không bị tồn đọng
  for (uint8_t i = 0; i < 8 && mqttClient.connected() && espWifiClient.available() > 0; i++) {
    mqttClient.loop();
  }

  espnowLogPendingDelivery();

  // Cập nhật trạng thái online/offline của node (6s timeout theo mục 1.7)
  if (now - lastStatusPollMs >= 250) {
    lastStatusPollMs = now;
    espnowPollNodeStatus(onNodeStatusChange);
  }

  // Đẩy toàn bộ gói nhận từ ESP-NOW (ACK đã được B đẩy lên đầu hàng đợi)
  drainEspNowQueue();
  handleSimulationIfEnabled();
}

bool mqtt_is_connected() {
  return g_mqttConnected;
}

int mqtt_last_state() {
  return g_mqttState;
}

void mqtt_get_node1_view(HubNodeView &out) {
  memset(&out, 0, sizeof(out));
  telemetry_pkt_t snap = {};
  bool online = false;

  if (getNodeSnapshot(1, snap, online)) {
    out.temp = snap.temp;
    out.hum = snap.hum;
    out.reading_id = snap.reading_id;
    out.applied_value = snap.applied_value;
    strncpy(out.state, state_str(snap.state), sizeof(out.state) - 1);
    out.online = online;
    out.is_sim = false;
  } else {
    HubConfig cfg;
    config_get(cfg);
    out.temp = cfg.sim_node1 ? simLastTemp : 0.0f;
    out.hum = cfg.sim_node1 ? simLastHum : 0.0f;
    out.reading_id = cfg.sim_node1 ? simReadingId : 0;
    out.applied_value = cfg.sim_node1 ? simAppliedValue : FAILSAFE_DUTY_PCT;
    strncpy(out.state, cfg.sim_node1 ? state_str(simState) : "offline", sizeof(out.state) - 1);
    out.online = cfg.sim_node1 && g_mqttConnected;
    out.is_sim = cfg.sim_node1;
  }
}
