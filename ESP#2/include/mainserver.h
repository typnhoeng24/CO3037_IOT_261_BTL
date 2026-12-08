#ifndef ___MAIN_SERVER__
#define ___MAIN_SERVER__

#include <WebServer.h>
#include "global.h"
#include "config_store.h"
#include "esp_now_helper.h"
#include "mqtt_hub.h"

#define HUB_BOOT_PIN 0
#define LED1_PIN 48

extern bool isAPMode;

String mainPage();
String settingsPage();

void startAP();
void setupServer();
void connectToWiFi();

void main_server_task(void *pvParameters);

#endif
