#ifndef __GLOBAL_H__
#define __GLOBAL_H__

#include <Arduino.h>
#include <WiFi.h>
#include <esp_wifi.h>
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "freertos/semphr.h"

extern float g_hum, g_temp;
extern bool g_sensorReady;
extern portMUX_TYPE g_sensorMux;

extern uint8_t broadcastAddress[6];

#endif