#include "global.h"

float g_hum  = 0.0f;
float g_temp = 0.0f;
bool g_sensorReady = false;
portMUX_TYPE g_sensorMux = portMUX_INITIALIZER_UNLOCKED;
