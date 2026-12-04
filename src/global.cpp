#include "global.h"

float g_hum  = 0.0f;
float g_temp = 0.0f;
bool g_sensorReady = false;
portMUX_TYPE g_sensorMux = portMUX_INITIALIZER_UNLOCKED;

//MAC Address of the receiver
uint8_t broadcastAddress[] = {0x10, 0x20, 0xba, 0x06, 0x57, 0xc8};

// Insert your SSID
//constexpr char WIFI_SSID[] = "ESP32-TRIPLE-H";
