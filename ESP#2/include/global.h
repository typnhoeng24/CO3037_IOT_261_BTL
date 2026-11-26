#ifndef __GLOBAL_H__
#define __GLOBAL_H__

#include <Arduino.h>
#include <WiFi.h>
#include <esp_wifi.h>
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "freertos/semphr.h"
 
// Thông tin AP riêng của ESP32
extern String ssid;
extern String password;
 
// Thông tin router từ trang /settings
extern String wifi_ssid;
extern String wifi_password;
 
// Trạng thái mạng dùng chung giữa các task
extern bool isWifiConnected;
extern SemaphoreHandle_t xBinarySemaphoreInternet;

// Địa chỉ MAC của ESP #2
extern uint8_t baseMac[6];

#endif