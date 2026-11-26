#include "global.h"
#include "sensor_RS485.h"

void setup(){
  //Serial.begin(115200);

  xTaskCreatePinnedToCore(
      sensor_RS485_task,        // Task function
      "sensor_RS485",           // Task name
      MODBUS_TASK_STACK_SIZE,   // Stack size in bytes (4096 B)
      NULL,                     // Task parameter
      MODBUS_TASK_PRIORITY,     // Priority
      NULL,                     // Task handle
      1                         // Pin to Core 1 (leave Core 0 for Wi-Fi/BLE)
  );
}

void loop(){

}