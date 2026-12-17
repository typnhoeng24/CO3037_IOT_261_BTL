#include "sensor_RS485.h"

ModbusMaster node;

void sensor_RS485_task(void* pvParameters) {
  // Initialize UART on D0 (RX, GPIO44) and D1 (TX, GPIO43) — datasheet: 8 data bits, no parity, 1 stop bit
  Serial1.begin(BAUD_RATE, SERIAL_8N1, RS485_RX_PIN, RS485_TX_PIN);

  // Bind ModbusMaster to Slave ID (datasheet default address = 0x01) over Serial1
  node.begin(SLAVE_ID, Serial1);

  TickType_t lastWakeTime = xTaskGetTickCount();

  Serial.println("SHT RS485 Modbus-RTU Reader Ready");

  while (1){
    // FC 0x03: read 2 registers from 0x0000 (0x0000 = Humidity x10, 0x0001 = Temperature x10)
    // Frame: 01 03 00 00 00 02 C4 0B
    uint8_t result = node.readHoldingRegisters(0x0000, 2);

    if (result == node.ku8MBSuccess) {
        uint16_t rawHum = node.getResponseBuffer(0);            // 0x0000: unsigned, e.g. 0x0102 = 258 -> 25.8 %RH
        int16_t rawTemp = (int16_t)node.getResponseBuffer(1);   // 0x0001: two's complement, e.g. 0xFF33 = -205 -> -20.5 °C

        float humidity = rawHum / 10.0f;
        float temperature = rawTemp / 10.0f;

        // Datasheet working range: -40..+60 °C, 0..100 %RH
        if (humidity < 0.0f || humidity > 100.0f || temperature < -40.0f || temperature > 60.0f) {
            Serial.printf("Out of range: T=%.1f °C, H=%.1f %%\n", temperature, humidity);
            vTaskDelayUntil(&lastWakeTime, pdMS_TO_TICKS(POLL_INTERVAL_MS));
            continue;
        }

        portENTER_CRITICAL(&g_sensorMux);
        g_hum = humidity;
        g_temp = temperature;
        g_sensorReady = true;
        portEXIT_CRITICAL(&g_sensorMux);

        Serial.printf("Temperature: %.1f °C | Humidity: %.1f %%\n", temperature, humidity);
    } else {
        Serial.printf("Modbus Read Error: 0x%02X\n", result);
    }

    // Sensor refreshes every 2 s, so POLL_INTERVAL_MS should be >= 2000
    vTaskDelayUntil(&lastWakeTime, pdMS_TO_TICKS(POLL_INTERVAL_MS));
  }
}
