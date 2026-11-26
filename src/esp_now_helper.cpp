#include "esp_now_helper.h"

esp_now_peer_info_t peerInfo;

//Create a struct_message called myData
struct_message myData;

unsigned long previousMillis = 0;           // Stores last time temperature was published
const long interval = POLL_INTERVAL_MS;     // Interval at which to publish sensor readings

unsigned int readingId = 0;

/*int getWiFiChannel(const char *ssid) {
  if (int n = WiFi.scanNetworks()) {
      for (uint8_t i=0; i<n; i++) {
          if (!strcmp(ssid, WiFi.SSID(i).c_str())) {
              return WiFi.channel(i);
          }
      }
  }
  return 0;
}*/

void OnDataSent(const uint8_t *mac_addr, esp_now_send_status_t status) {
  Serial.print("\r\nLast Packet Send Status:\t");
  Serial.println(status == ESP_NOW_SEND_SUCCESS ? "Delivery Success" : "Delivery Fail");
}

static bool initEspNow() {
  // Lock radio to Channel 1 without scanning or connecting to an AP
  esp_wifi_set_promiscuous(true);
  esp_wifi_set_channel(ESPNOW_CHANNEL, WIFI_SECOND_CHAN_NONE);
  esp_wifi_set_promiscuous(false);

  if (esp_now_init() != ESP_OK) {
    Serial.println("[ESP-NOW] Error initializing ESP-NOW");
    return false;
  }

  esp_now_register_send_cb(esp_now_send_cb_t(OnDataSent));

  memset(&peerInfo, 0, sizeof(peerInfo));
  memcpy(peerInfo.peer_addr, broadcastAddress, 6);
  peerInfo.channel = ESPNOW_CHANNEL;
  peerInfo.encrypt = false;

  if (esp_now_add_peer(&peerInfo) != ESP_OK) {
    Serial.println("[ESP-NOW] Failed to add peer");
    return false;
  }

  Serial.printf("[ESP-NOW] Initialized on Channel %d\n", ESPNOW_CHANNEL);
  return true;
}

void esp_now_task(void *pvParameters) {
  if (!initEspNow()) {
    vTaskDelete(NULL);
  }

  TickType_t lastWakeTime = xTaskGetTickCount();

  while (1) {
    bool ready = false;
    float temp = 0.0f;
    float hum = 0.0f;

    portENTER_CRITICAL(&g_sensorMux);
    ready = g_sensorReady;
    temp = g_temp;
    hum = g_hum;
    portEXIT_CRITICAL(&g_sensorMux);

    if (ready) {
      myData.id = BOARD_ID;
      myData.temp = temp;
      myData.hum = hum;
      myData.readingId = ++readingId;

      esp_err_t result = esp_now_send(broadcastAddress, (uint8_t *)&myData, sizeof(myData));
      if (result != ESP_OK) {
        Serial.printf("[ESP-NOW] Send queue error: 0x%X\n", result);
      }
    }

    vTaskDelayUntil(&lastWakeTime, pdMS_TO_TICKS(POLL_INTERVAL_MS));
  }
}
