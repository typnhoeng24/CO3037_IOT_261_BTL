#include "esp_now_helper.h"

static struct_message boardsStruct[2] = {
  {1, 0.0f, 0.0f, 0},
  {2, 0.0f, 0.0f, 0}
};

static portMUX_TYPE espNowMux = portMUX_INITIALIZER_UNLOCKED;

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

// ESP32 Arduino Core 3.x ESP-NOW receive callback
void OnDataRecv(const esp_now_recv_info_t *info, const uint8_t *incomingData, int len) {
  if (len != sizeof(struct_message)) {
    return;
  }

  struct_message incomingReadings;
  memcpy(&incomingReadings, incomingData, sizeof(incomingReadings));

  // Guard array bounds (valid board IDs: 1 or 2)
  if (incomingReadings.id >= 1 && incomingReadings.id <= 2) {
    uint8_t idx = incomingReadings.id - 1;
    portENTER_CRITICAL(&espNowMux);
    boardsStruct[idx].id        = incomingReadings.id;
    boardsStruct[idx].temp      = incomingReadings.temp;
    boardsStruct[idx].hum       = incomingReadings.hum;
    boardsStruct[idx].readingId = incomingReadings.readingId;
    portEXIT_CRITICAL(&espNowMux);
  }
}

void initEspNow() {
  if (esp_now_init() != ESP_OK) {
    Serial.println("[ESP-NOW] Error initializing ESP-NOW");
    return;
  }
  esp_now_register_recv_cb(OnDataRecv);
  Serial.println("[ESP-NOW] Receiver initialized");
}

void getBoardData(uint8_t boardIndex, struct_message &dest) {
  if (boardIndex >= 2) return;
  portENTER_CRITICAL(&espNowMux);
  dest = boardsStruct[boardIndex];
  portEXIT_CRITICAL(&espNowMux);
}