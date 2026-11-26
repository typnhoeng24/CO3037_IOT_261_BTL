#include "global.h"
#include "sensor_RS485.h"

void setup(){
  xTaskCreate(sensor_RS485_task, "sensor_RS485", 4096, NULL, 2, NULL);
}

void loop(){

}