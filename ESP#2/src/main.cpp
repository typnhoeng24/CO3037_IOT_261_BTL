#include <Arduino.h>
#include "global.h"
#include "mainserver.h"

/*
void led_blinky(void *pvParameters) {
  pinMode(GPIO_NUM_48, OUTPUT); // Initialize LED pin

  while(1) {
    digitalWrite(GPIO_NUM_48, HIGH); // Turn ON LED
    vTaskDelay(1000);
    digitalWrite(GPIO_NUM_48, LOW); // Turn OFF LED
    vTaskDelay(1000);
  }
}*/

void internet_task(void *pvParameters);   

void internet_task(void *pvParameters)
{
  while (1)
  {
    // Bị chặn ở đây đến khi main_server_task
    // gọi xSemaphoreGive()
    if (xSemaphoreTake(xBinarySemaphoreInternet,
                       portMAX_DELAY) == pdTRUE)
    {
      Serial.println("[NET] Internet ready");
      // kết nối CoreIOT (MQTT), NTP ...
    }
  }
}

void setup() {
  // put your setup code here, to run once for task creation
  //xTaskCreate(led_blinky, "LED Control", 2048, NULL, 2, NULL);
  xBinarySemaphoreInternet = xSemaphoreCreateBinary();

  xTaskCreate(main_server_task, "server",   8192, NULL, 2, NULL);
  xTaskCreate(internet_task,    "internet", 4096, NULL, 1, NULL);


}

void loop() {
  Serial.println("Hello Custom Board");
  vTaskDelay(pdMS_TO_TICKS(1000));
}