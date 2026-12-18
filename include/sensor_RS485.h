#ifndef __SENSOR_RS485_H__
#define __SENSOR_RS485_H__

// ESP32-S3 Pin Definitions
#define RS485_RX_PIN 44
#define RS485_TX_PIN 43

// Sensor Modbus Settings
#define SLAVE_ID   0x01
#define BAUD_RATE  4800

// FreeRTOS Task Settings
#define MODBUS_TASK_STACK_SIZE 4096
#define MODBUS_TASK_PRIORITY   2
#define POLL_INTERVAL_MS       2000
#define MODBUS_CORE            1

#include "global.h"
#include "ModbusMaster.h"

void sensor_RS485_task(void* pvParameters);


#endif