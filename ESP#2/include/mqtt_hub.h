#ifndef __MQTT_HUB_H__
#define __MQTT_HUB_H__

#include <Arduino.h>
#include <WiFi.h>
#include <PubSubClient.h>
#include <Arduino_JSON.h>
#include "global.h"
#include "config_store.h"
#include "esp_now_helper.h"

struct HubNodeView {
  float    temp;
  float    hum;
  uint32_t reading_id;
  uint8_t  applied_value;
  char     state[16];
  bool     online;
  bool     is_sim;
};

void mqtt_hub_init();
void mqtt_hub_loop();

bool mqtt_is_connected();
int  mqtt_last_state();
void mqtt_get_node1_view(HubNodeView &out);

#endif
