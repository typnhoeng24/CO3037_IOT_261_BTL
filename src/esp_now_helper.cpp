// esp_now_helper.cpp — node (sensor ESP) side
#include "esp_now_helper.h"

// broadcastAddress (global) must be the hub's STA MAC, not FF:FF:FF:FF:FF:FF:
// unicast gets a MAC-level ACK, which is what the rescan logic relies on.

static QueueHandle_t cmdQueue = NULL;

// Fan state shared between cmd_task (writer) and esp_now_task (reader)
static portMUX_TYPE fanMux = portMUX_INITIALIZER_UNLOCKED;
static uint8_t s_appliedValue = FAILSAFE_DUTY_PCT;
static uint8_t s_state        = ST_FAILSAFE;    // no lease at boot

static volatile uint8_t  s_sendFailCount = 0;
static uint8_t           s_channel       = ESPNOW_FALLBACK_CHANNEL;
static uint32_t          s_lastScanMs    = 0;
static uint32_t          s_readingId     = 0;   // reading_id, resets on reboot (contract 4.1)

// ---------- Channel discovery ----------
static int scanHubChannel() {
  int n = WiFi.scanNetworks(false, false, false, 120, 0, HUB_AP_SSID);
  int ch = 0;
  for (int i = 0; i < n; i++) {
    if (WiFi.SSID(i) == HUB_AP_SSID) { ch = WiFi.channel(i); break; }
  }
  WiFi.scanDelete();
  return ch;
}

static void setChannel(uint8_t ch) {
  esp_wifi_set_promiscuous(true);
  esp_wifi_set_channel(ch, WIFI_SECOND_CHAN_NONE);
  esp_wifi_set_promiscuous(false);
  s_channel = ch;
}

static void rescanChannel() {
  s_lastScanMs = millis();
  int ch = scanHubChannel();
  if (ch > 0) {
    setChannel(ch);
    Serial.printf("[ESP-NOW] Hub found on channel %d\n", ch);
  } else {
    setChannel(s_channel);   // scan leaves the radio elsewhere; go back
    Serial.println("[ESP-NOW] Hub not found, keeping channel");
  }
  s_sendFailCount = 0;
}

// ---------- Callbacks (WiFi task: keep short) ----------
static void OnDataSent(const uint8_t *mac_addr, esp_now_send_status_t status) {
  if (status == ESP_NOW_SEND_SUCCESS) s_sendFailCount = 0;
  else if (s_sendFailCount < 255)     s_sendFailCount++;
}

static void OnDataRecv(const esp_now_recv_info_t *info, const uint8_t *data, int len) {
  if (len != sizeof(cmd_pkt_t) || data[0] != MSG_CMD || data[1] != BOARD_ID) return;
  cmd_pkt_t cmd;
  memcpy(&cmd, data, sizeof(cmd));
  xQueueSend(cmdQueue, &cmd, 0);
}

// ---------- Fan ----------
static void applyFan(uint8_t pct) {
  ledcWrite(FAN_PIN, (uint32_t)pct * 255 / 100);   // 1.4: % -> duty 0..255
}

static void setFanState(uint8_t pct, uint8_t state) {
  applyFan(pct);
  portENTER_CRITICAL(&fanMux);
  s_appliedValue = pct;
  s_state        = state;
  portEXIT_CRITICAL(&fanMux);
}

// ---------- Init ----------
bool initEspNowNode() {
  cmdQueue = xQueueCreate(4, sizeof(cmd_pkt_t));
  
  WiFi.mode(WIFI_STA);
  WiFi.disconnect();

  ledcAttach(FAN_PIN, FAN_PWM_FREQ, FAN_PWM_RES);
  applyFan(FAILSAFE_DUTY_PCT);                     // no lease yet -> failsafe

  int ch = scanHubChannel();
  setChannel(ch > 0 ? ch : ESPNOW_FALLBACK_CHANNEL);
  s_lastScanMs = millis();

  if (esp_now_init() != ESP_OK) {
    Serial.println("[ESP-NOW] Error initializing ESP-NOW");
    return false;
  }
  esp_now_register_send_cb(esp_now_send_cb_t(OnDataSent));
  esp_now_register_recv_cb(OnDataRecv);

  esp_now_peer_info_t peer = {};
  memcpy(peer.peer_addr, broadcastAddress, 6);
  peer.channel = 0;              // 0 = current channel, so rescans need no peer update
  peer.ifidx   = WIFI_IF_STA;
  peer.encrypt = false;
  if (esp_now_add_peer(&peer) != ESP_OK) {
    Serial.println("[ESP-NOW] Failed to add peer");
    return false;
  }

  Serial.printf("[ESP-NOW] Node %d on channel %d (%s)\n",
                BOARD_ID, s_channel, ch > 0 ? "hub found" : "fallback");
  return true;
}

// ---------- CMD task (1.6b, 1.8; contract v0.3 §6) ----------
// Commands are absolute values: every valid CMD is applied and ACKed, no cmd_id filtering.
void cmd_task(void *pvParameters) {
  uint32_t leaseDeadline = 0;
  bool     leaseActive   = false;

  while (1) {
    cmd_pkt_t cmd;
    if (xQueueReceive(cmdQueue, &cmd, pdMS_TO_TICKS(100)) == pdTRUE) {
      ack_pkt_t ack = {};
      ack.type   = MSG_ACK;
      ack.id     = BOARD_ID;
      ack.cmd_id = cmd.cmd_id;
      ack.target = cmd.target;

      if (!cmd_valid(cmd.target, cmd.value, cmd.ttl_s)) {
        ack.result = RES_INVALID;                 // not applied, lease untouched
      } else {
        leaseDeadline = millis() + (uint32_t)cmd.ttl_s * 1000;
        leaseActive   = true;
        setFanState(cmd.value, ST_OK);
        ack.result = RES_APPLIED;
      }

      portENTER_CRITICAL(&fanMux);
      ack.applied_value = s_appliedValue;
      ack.state         = s_state;
      portEXIT_CRITICAL(&fanMux);

      esp_now_send(broadcastAddress, (const uint8_t *)&ack, sizeof(ack));   // right away, before telemetry
      Serial.printf("[CMD] cmd_id=%lu value=%u -> %s, fan=%u%%\n",
                    (unsigned long)cmd.cmd_id, cmd.value, result_str(ack.result), ack.applied_value);
    }

    // Lease expired -> failsafe
    if (leaseActive && (int32_t)(millis() - leaseDeadline) >= 0) {
      leaseActive = false;
      setFanState(FAILSAFE_DUTY_PCT, ST_FAILSAFE);
      Serial.println("[CMD] Lease expired -> failsafe");
    }
  }
}

// ---------- Telemetry task ----------
void esp_now_task(void *pvParameters) {
  TickType_t lastWakeTime = xTaskGetTickCount();

  while (1) {
    if (s_sendFailCount >= SEND_FAIL_RESCAN &&
        millis() - s_lastScanMs >= RESCAN_MIN_INTERVAL_MS) {
      rescanChannel();
    }

    bool ready = false;
    float temp = 0.0f, hum = 0.0f;
    portENTER_CRITICAL(&g_sensorMux);
    ready = g_sensorReady;
    temp  = g_temp;
    hum   = g_hum;
    portEXIT_CRITICAL(&g_sensorMux);

    if (ready) {
      telemetry_pkt_t pkt = {};
      pkt.type      = MSG_TELEMETRY;
      pkt.id        = BOARD_ID;
      pkt.reading_id = ++s_readingId;
      pkt.temp      = temp;
      pkt.hum       = hum;

      portENTER_CRITICAL(&fanMux);
      pkt.applied_value = s_appliedValue;
      pkt.state         = s_state;
      portEXIT_CRITICAL(&fanMux);

      esp_err_t result = esp_now_send(broadcastAddress, (const uint8_t *)&pkt, sizeof(pkt));
      if (result != ESP_OK) {
        Serial.printf("[ESP-NOW] Send queue error: 0x%X\n", result);
      }
    }

    vTaskDelayUntil(&lastWakeTime, pdMS_TO_TICKS(TELEMETRY_PERIOD_MS));
  }
}