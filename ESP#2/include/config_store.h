#ifndef __CONFIG_STORE_H__
#define __CONFIG_STORE_H__

#include <Arduino.h>

// Giá trị mặc định khi NVS chưa có cấu hình (đổi được trực tiếp qua trang /settings)
#define DEFAULT_MQTT_HOST      "0.0.0.0"
#define DEFAULT_MQTT_PORT      1883
#define DEFAULT_MQTT_USER      "<mqtt_username>"
#define DEFAULT_MQTT_PASS      "<mqtt_password>"
#define DEFAULT_MQTT_CLIENT_ID "esp-hub-01"
#define DEFAULT_SIM_NODE1      false

struct HubConfig {
  char     wifi_ssid[64];
  char     wifi_pass[64];
  char     mqtt_host[64];
  uint16_t mqtt_port;
  char     mqtt_user[64];
  char     mqtt_pass[64];
  char     mqtt_client_id[40];
  bool     sim_node1;
};

void config_init();
void config_get(HubConfig &out);

// Lưu thông tin Wi-Fi vào NVS (giữ lại sau khi mất điện / reset)
bool config_save_wifi(const String &ssid, const String &pass, bool keepPassIfEmpty = false);

// Xóa thông tin Wi-Fi đã lưu khỏi NVS
bool config_clear_wifi();

// Lưu thông tin MQTT vào NVS và báo mqtt_hub kết nối lại ngay
bool config_save_mqtt(
    const String &host,
    uint16_t port,
    const String &user,
    const String &pass,
    const String &clientId,
    bool simNode1,
    bool keepPassIfEmpty = true);

// Khôi phục cấu hình MQTT mặc định (giữ nguyên Wi-Fi đã lưu)
bool config_reset_mqtt();

// Kiểm tra và xóa cờ cấu hình MQTT đã thay đổi
bool config_consume_mqtt_dirty();

#endif
