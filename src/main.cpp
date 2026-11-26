#include "global.h"
#include "sensor_RS485.h"
#include "esp_now_helper.h"

void setup() {
  Serial.begin(115200);
  delay(1000);

  // Pure STA mode for ESP-NOW (no AP connection)
  WiFi.mode(WIFI_STA);
  WiFi.disconnect();

  xTaskCreatePinnedToCore(
      sensor_RS485_task,        // Task function
      "sensor_RS485",           // Task name
      MODBUS_TASK_STACK_SIZE,   // Stack size in bytes (4096 B)
      NULL,                     // Task parameter
      MODBUS_TASK_PRIORITY,     // Priority
      NULL,                     // Task handle
      1                         // Pin to Core 1
  );

  xTaskCreatePinnedToCore(
      esp_now_task,             // Task function
      "esp_now_task",           // Task name
      ESPNOW_TASK_STACK_SIZE,   // Stack size in bytes (4096 B)
      NULL,                     // Task parameter
      ESPNOW_TASK_PRIORITY,     // Priority
      NULL,                     // Task handle
      0                         // Pin to Core 0
  );
}

void loop() {
  
}