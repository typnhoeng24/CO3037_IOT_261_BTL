#ifndef __ESP_NOW_HELPER_H__
#define __ESP_NOW_HELPER_H__

#include "global.h"
#include "esp_now.h"
#include "sensor_RS485.h"

// Set your Board ID (ESP32 Sender #1 = BOARD_ID 1, ESP32 Sender #2 = BOARD_ID 2, etc)
#define BOARD_ID 1

// Pure ESP-NOW fixed channel (matches receiver default SoftAP channel)
#define ESPNOW_CHANNEL 1

// FreeRTOS Task Settings
#define ESPNOW_TASK_STACK_SIZE 4096
#define ESPNOW_TASK_PRIORITY   2

//Structure example to send data
//Must match the receiver structure
typedef struct struct_message {
    int id;
    float temp;
    float hum;
    unsigned int readingId;
} struct_message;

//int getWiFiChannel(const char *ssid);
void OnDataSent(const uint8_t *mac_addr, esp_now_send_status_t status);
void esp_now_task(void *pvParameters);

#endif