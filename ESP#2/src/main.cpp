#include "global.h"
#include "mainserver.h"
#include "esp_now_helper.h"

void internet_task(void *pvParameters)
{
  while (1)
  {
    if (xSemaphoreTake(xBinarySemaphoreInternet, portMAX_DELAY) == pdTRUE)
    {
      Serial.println("[NET] Internet ready");
      // Connect CoreIOT (MQTT)
    }
  }
}

void setup() {
  xBinarySemaphoreInternet = xSemaphoreCreateBinary();
  Serial.begin(115200);
  delay(1000);

  WiFi.mode(WIFI_AP_STA);

  Serial.print("[DEFAULT] ESP32 Board MAC Address: ");
  readMacAddress();

  initEspNow();

  xTaskCreate(main_server_task, "server",   8192, NULL, 2, NULL);
  xTaskCreate(internet_task,    "internet", 4096, NULL, 1, NULL);
}

void loop() {
  
}