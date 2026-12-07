// esp_now_helper.h — node (sensor ESP) side
#ifndef __ESP_NOW_HELPER_H__
#define __ESP_NOW_HELPER_H__

#include <esp_now.h>
#include "global.h"
#include "sensor_RS485.h"
#include "esp_now_protocol.h"

// Node id (team_agreements 1.3): node1 = 1, node2 = 2, ...
#define BOARD_ID 1

// Channel discovery (1.10): the hub keeps its SoftAP up in WIFI_AP_STA,
// and the SoftAP always sits on the same channel as the hub's router link.
#define HUB_AP_SSID              "ESP32-TRIPLE-H"
#define ESPNOW_FALLBACK_CHANNEL  1
#define SEND_FAIL_RESCAN         3        // consecutive MAC-level failures before rescanning
#define RESCAN_MIN_INTERVAL_MS   10000

// Fan (1.4): mini PWM fan, SIG driven directly
#define FAN_PIN        8                  // TODO: confirm GPIO of the D port the fan is plugged into
#define FAN_PWM_FREQ   5000
#define FAN_PWM_RES    8                  // duty 0..255

// FreeRTOS (1.8): CMD task above telemetry task, both pinned to the same core
#define ESPNOW_CORE             1
#define ESPNOW_TASK_STACK_SIZE  4096
#define ESPNOW_TASK_PRIORITY    2
#define CMD_TASK_STACK_SIZE     4096
#define CMD_TASK_PRIORITY       3

bool initEspNowNode();                    // call once in setup(), before the tasks
void esp_now_task(void *pvParameters);    // telemetry every TELEMETRY_PERIOD_MS
void cmd_task(void *pvParameters);        // CMD -> fan -> ACK, plus lease/failsafe

#endif