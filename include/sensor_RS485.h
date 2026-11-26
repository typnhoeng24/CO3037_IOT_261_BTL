#ifndef __SENSOR_RS485_H__
#define __SENSOR_RS485_H__

// ESP32-S3 Pin Definitions
#define RS485_RX_PIN 7  // D4 -> connects to converter TX/RO
#define RS485_TX_PIN 6  // D3 -> connects to converter RX/DI

// Sensor Modbus Settings
#define SLAVE_ID   4
#define BAUD_RATE  9600  // PR-300BYH default is 4800 (try 9600 if timeout occurs)

// FreeRTOS Task Settings
#define MODBUS_TASK_STACK_SIZE 4096
#define MODBUS_TASK_PRIORITY   2
#define POLL_INTERVAL_MS       2000

#include "global.h"
#include "ModbusMaster.h"

void sensor_RS485_task(void* pvParameters);


#endif