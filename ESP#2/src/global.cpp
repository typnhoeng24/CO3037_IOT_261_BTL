#include "global.h"

String ssid     = "ESP32-TRIPLE-H";  // tên AP riêng!
String password = "12345678";      // >= 8 ký tự
 
String wifi_ssid     = "";         // gán bởi /connect
String wifi_password = "";
 
bool isWifiConnected = false;
SemaphoreHandle_t xBinarySemaphoreInternet = NULL;

uint8_t baseMac[6] = {0};
