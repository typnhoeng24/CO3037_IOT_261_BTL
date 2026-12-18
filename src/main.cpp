#include "global.h"
#include "sensor_RS485.h"
#include "esp_now_helper.h"
#include <math.h>

void sensor_sim_task(void *pvParameters) {
  TickType_t lastWakeTime = xTaskGetTickCount();
  uint32_t step = 0;

  Serial.println("[SIM] Simulated sensor running");

  while (1) {
    // Slow sine wave (~2 min period) plus small noise, kept inside the contract range
    float phase = step * (2.0f * PI / 60.0f);
    float temperature = 30.0f + 5.0f  * sinf(phase) + random(-10, 11) / 20.0f;   // ~24.5..35.5 °C
    float humidity    = 65.0f - 10.0f * sinf(phase) + random(-10, 11) / 10.0f;   // ~54..76 %RH

    // Same resolution as the real sensor (0.1)
    temperature = roundf(temperature * 10.0f) / 10.0f;
    humidity    = roundf(humidity    * 10.0f) / 10.0f;

    portENTER_CRITICAL(&g_sensorMux);
    g_temp = temperature;
    g_hum  = humidity;
    g_sensorReady = true;
    portEXIT_CRITICAL(&g_sensorMux);

    Serial.printf("[SIM] Temperature: %.1f °C | Humidity: %.1f %%\n", temperature, humidity);
    step++;
    vTaskDelayUntil(&lastWakeTime, pdMS_TO_TICKS(TELEMETRY_PERIOD_MS));
  }
}

void setup() {
  Serial.begin(115200);
  delay(1000);

  if (!initEspNowNode()) return;     // WiFi STA, fan PWM, channel scan, ESP-NOW, peer

  //xTaskCreate(sensor_sim_task,   "sensor", 4096, NULL, 1, NULL);
  xTaskCreatePinnedToCore(sensor_RS485_task, "rs485", MODBUS_TASK_STACK_SIZE, NULL, MODBUS_TASK_PRIORITY, NULL, MODBUS_CORE);
  xTaskCreatePinnedToCore(cmd_task,     "cmd",     CMD_TASK_STACK_SIZE,    NULL, CMD_TASK_PRIORITY,    NULL, ESPNOW_CORE);
  xTaskCreatePinnedToCore(esp_now_task, "espnow",  ESPNOW_TASK_STACK_SIZE, NULL, ESPNOW_TASK_PRIORITY, NULL, ESPNOW_CORE);
}

void loop() {
  
}