#include "sensor_RS485.h"

ModbusMaster node;

void sensor_RS485_task(void* pvParameters) {
  // Initialize UART1 on D4 (RX) and D3 (TX)
  Serial1.begin(BAUD_RATE, SERIAL_8N1, RS485_RX_PIN, RS485_TX_PIN);

  // Bind ModbusMaster to Slave ID 1 over Serial1
  node.begin(SLAVE_ID, Serial1);

  TickType_t lastWakeTime = xTaskGetTickCount();

  Serial.println("PR-300BYH-WS-N01 ModbusMaster Reader Ready");

  while (1){
    // Read 2 holding registers starting at 0x0000 (0x0000 = Humidity, 0x0001 = Temperature)
    uint8_t result = node.readHoldingRegisters(0x0000, 2);

    if (result == node.ku8MBSuccess) {
        uint16_t rawHum = node.getResponseBuffer(0);            // Register 0x0000 (unsigned)
        int16_t rawTemp = (int16_t)node.getResponseBuffer(1);   // Register 0x0001 (signed for < 0°C)

        float humidity = rawHum / 10.0f;
        float temperature = rawTemp / 10.0f;

        portENTER_CRITICAL(&g_sensorMux);
        g_hum = humidity;
        g_temp = temperature;
        g_sensorReady = true;
        portEXIT_CRITICAL(&g_sensorMux);

        Serial.printf("Temperature: %.1f °C | Humidity: %.1f %%\n", temperature, humidity);
    } else {
        Serial.printf("Modbus Read Error: 0x%02X\n", result);
    }

    vTaskDelayUntil(&lastWakeTime, pdMS_TO_TICKS(POLL_INTERVAL_MS));
  }
}