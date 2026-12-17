#include "global.h"
#include "config_store.h"
#include "mainserver.h"
#include "esp_now_helper.h"
#include "mqtt_hub.h"

void internet_task(void *pvParameters)
{
  mqtt_hub_init();

  bool announcedReady = false;
  while (1)
  {
    if (!announcedReady && WiFi.status() == WL_CONNECTED)
    {
      announcedReady = true;
      Serial.println("[NET] Internet/LAN ready -> khoi dong MQTT Hub");
    }
    mqtt_hub_loop();
    vTaskDelay(pdMS_TO_TICKS(10));
  }
}

void setup() {
  xBinarySemaphoreInternet = xSemaphoreCreateBinary();
#if ARDUINO_USB_MODE && ARDUINO_USB_CDC_ON_BOOT
  // Tránh HWCDC::write() block 2s/lần khi cắm USB vào PC mà không mở Serial Monitor
  Serial.setTxBufferSize(2048);
  Serial.setTxTimeoutMs(0);
#endif
  Serial.begin(115200);
  delay(1000);

  config_init();

  WiFi.mode(WIFI_AP_STA);

  Serial.print("[DEFAULT] ESP32 Board MAC Address: ");
  readMacAddress();

  initEspNow();

  xTaskCreate(main_server_task, "server",   8192, NULL, 2, NULL);
  xTaskCreate(internet_task,    "internet", 6144, NULL, 1, NULL);
}

void loop() {
  vTaskDelay(pdMS_TO_TICKS(1000));
}
