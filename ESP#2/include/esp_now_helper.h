#ifndef __ESP_NOW_HELPER_H__
#define __ESP_NOW_HELPER_H__

#include <esp_now.h>
#include <Arduino_JSON.h>
#include "global.h"

typedef struct struct_message {
  int id;
  float temp;
  float hum;
  unsigned int readingId;
} struct_message;

void readMacAddress();
void initEspNow();
void getBoardData(uint8_t boardIndex, struct_message &dest);

#endif