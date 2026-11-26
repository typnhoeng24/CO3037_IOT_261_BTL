#include "global.h"

float g_hum  = 0.0f;
float g_temp = 0.0f;
bool g_sensorReady = false;
portMUX_TYPE g_sensorMux = portMUX_INITIALIZER_UNLOCKED;

//MAC Address of the receiver
//TODO: change the address accordingly to our borrowed ESP32 
uint8_t broadcastAddress[] = {0xf0, 0xf5, 0xbd, 0x45, 0x1b, 0x74};

// Insert your SSID
//constexpr char WIFI_SSID[] = "ESP32-TRIPLE-H";
