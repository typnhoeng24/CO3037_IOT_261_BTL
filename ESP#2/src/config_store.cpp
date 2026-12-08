#include "config_store.h"
#include <Preferences.h>
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"

static const char *NVS_NAMESPACE = "hub_cfg";

static HubConfig g_cfg;
static SemaphoreHandle_t g_cfgMutex = NULL;
static volatile bool g_mqttDirty = true;

static void copyStr(char *dst, size_t dstSize, const String &src) {
  if (dstSize == 0) return;
  size_t len = src.length();
  if (len >= dstSize) len = dstSize - 1;
  memcpy(dst, src.c_str(), len);
  dst[len] = '\0';
}

static void applyDefaults(HubConfig &cfg) {
  memset(&cfg, 0, sizeof(cfg));
  copyStr(cfg.mqtt_host, sizeof(cfg.mqtt_host), DEFAULT_MQTT_HOST);
  cfg.mqtt_port = DEFAULT_MQTT_PORT;
  copyStr(cfg.mqtt_user, sizeof(cfg.mqtt_user), DEFAULT_MQTT_USER);
  copyStr(cfg.mqtt_pass, sizeof(cfg.mqtt_pass), DEFAULT_MQTT_PASS);
  copyStr(cfg.mqtt_client_id, sizeof(cfg.mqtt_client_id), DEFAULT_MQTT_CLIENT_ID);
  cfg.sim_node1 = DEFAULT_SIM_NODE1;
}

void config_init() {
  if (g_cfgMutex == NULL) {
    g_cfgMutex = xSemaphoreCreateMutex();
  }

  HubConfig loaded;
  applyDefaults(loaded);

  Preferences prefs;
  if (prefs.begin(NVS_NAMESPACE, true)) {
    copyStr(loaded.wifi_ssid, sizeof(loaded.wifi_ssid), prefs.getString("wifi_ssid", ""));
    copyStr(loaded.wifi_pass, sizeof(loaded.wifi_pass), prefs.getString("wifi_pass", ""));
    copyStr(loaded.mqtt_host, sizeof(loaded.mqtt_host), prefs.getString("mqtt_host", DEFAULT_MQTT_HOST));
    uint16_t port = prefs.getUShort("mqtt_port", DEFAULT_MQTT_PORT);
    loaded.mqtt_port = (port > 0) ? port : DEFAULT_MQTT_PORT;
    copyStr(loaded.mqtt_user, sizeof(loaded.mqtt_user), prefs.getString("mqtt_user", DEFAULT_MQTT_USER));
    copyStr(loaded.mqtt_pass, sizeof(loaded.mqtt_pass), prefs.getString("mqtt_pass", DEFAULT_MQTT_PASS));
    copyStr(loaded.mqtt_client_id, sizeof(loaded.mqtt_client_id), prefs.getString("mqtt_cid", DEFAULT_MQTT_CLIENT_ID));
    loaded.sim_node1 = prefs.getBool("sim_node1", DEFAULT_SIM_NODE1);
    prefs.end();
  }

  if (strlen(loaded.mqtt_host) == 0) {
    copyStr(loaded.mqtt_host, sizeof(loaded.mqtt_host), DEFAULT_MQTT_HOST);
  }
  if (strlen(loaded.mqtt_client_id) == 0) {
    copyStr(loaded.mqtt_client_id, sizeof(loaded.mqtt_client_id), DEFAULT_MQTT_CLIENT_ID);
  }

  if (g_cfgMutex != NULL && xSemaphoreTake(g_cfgMutex, portMAX_DELAY) == pdTRUE) {
    g_cfg = loaded;
    g_mqttDirty = true;
    xSemaphoreGive(g_cfgMutex);
  } else {
    g_cfg = loaded;
    g_mqttDirty = true;
  }

  Serial.printf(
      "[CFG] Loaded: WiFi='%s', MQTT=%s:%u (user='%s', client='%s', sim_node1=%d)\n",
      loaded.wifi_ssid,
      loaded.mqtt_host,
      loaded.mqtt_port,
      loaded.mqtt_user,
      loaded.mqtt_client_id,
      loaded.sim_node1 ? 1 : 0);
}

void config_get(HubConfig &out) {
  if (g_cfgMutex != NULL && xSemaphoreTake(g_cfgMutex, portMAX_DELAY) == pdTRUE) {
    out = g_cfg;
    xSemaphoreGive(g_cfgMutex);
  } else {
    out = g_cfg;
  }
}

bool config_save_wifi(const String &ssid, const String &pass, bool keepPassIfEmpty) {
  String cleanSsid = ssid;
  cleanSsid.trim();
  if (cleanSsid.isEmpty()) {
    return false;
  }

  HubConfig next;
  config_get(next);
  copyStr(next.wifi_ssid, sizeof(next.wifi_ssid), cleanSsid);
  if (!keepPassIfEmpty || !pass.isEmpty()) {
    copyStr(next.wifi_pass, sizeof(next.wifi_pass), pass);
  }

  Preferences prefs;
  if (!prefs.begin(NVS_NAMESPACE, false)) {
    return false;
  }
  prefs.putString("wifi_ssid", next.wifi_ssid);
  prefs.putString("wifi_pass", next.wifi_pass);
  prefs.end();

  if (g_cfgMutex != NULL && xSemaphoreTake(g_cfgMutex, portMAX_DELAY) == pdTRUE) {
    g_cfg = next;
    xSemaphoreGive(g_cfgMutex);
  } else {
    g_cfg = next;
  }

  Serial.printf("[CFG] Saved WiFi SSID='%s'\n", next.wifi_ssid);
  return true;
}

bool config_clear_wifi() {
  HubConfig next;
  config_get(next);
  next.wifi_ssid[0] = '\0';
  next.wifi_pass[0] = '\0';

  Preferences prefs;
  if (!prefs.begin(NVS_NAMESPACE, false)) {
    return false;
  }
  prefs.remove("wifi_ssid");
  prefs.remove("wifi_pass");
  prefs.end();

  if (g_cfgMutex != NULL && xSemaphoreTake(g_cfgMutex, portMAX_DELAY) == pdTRUE) {
    g_cfg = next;
    xSemaphoreGive(g_cfgMutex);
  } else {
    g_cfg = next;
  }

  Serial.println("[CFG] Cleared saved WiFi credentials");
  return true;
}

bool config_save_mqtt(
    const String &host,
    uint16_t port,
    const String &user,
    const String &pass,
    const String &clientId,
    bool simNode1,
    bool keepPassIfEmpty) {
  String cleanHost = host;
  cleanHost.trim();
  if (cleanHost.isEmpty() || port == 0) {
    return false;
  }

  String cleanUser = user;
  cleanUser.trim();

  String cleanCid = clientId;
  cleanCid.trim();
  if (cleanCid.isEmpty()) {
    cleanCid = DEFAULT_MQTT_CLIENT_ID;
  }

  HubConfig next;
  config_get(next);
  copyStr(next.mqtt_host, sizeof(next.mqtt_host), cleanHost);
  next.mqtt_port = port;
  copyStr(next.mqtt_user, sizeof(next.mqtt_user), cleanUser);
  if (cleanUser.isEmpty()) {
    next.mqtt_pass[0] = '\0';
  } else if (!keepPassIfEmpty || !pass.isEmpty()) {
    copyStr(next.mqtt_pass, sizeof(next.mqtt_pass), pass);
  }
  copyStr(next.mqtt_client_id, sizeof(next.mqtt_client_id), cleanCid);
  next.sim_node1 = simNode1;

  Preferences prefs;
  if (!prefs.begin(NVS_NAMESPACE, false)) {
    return false;
  }
  prefs.putString("mqtt_host", next.mqtt_host);
  prefs.putUShort("mqtt_port", next.mqtt_port);
  prefs.putString("mqtt_user", next.mqtt_user);
  prefs.putString("mqtt_pass", next.mqtt_pass);
  prefs.putString("mqtt_cid", next.mqtt_client_id);
  prefs.putBool("sim_node1", next.sim_node1);
  prefs.end();

  if (g_cfgMutex != NULL && xSemaphoreTake(g_cfgMutex, portMAX_DELAY) == pdTRUE) {
    g_cfg = next;
    g_mqttDirty = true;
    xSemaphoreGive(g_cfgMutex);
  } else {
    g_cfg = next;
    g_mqttDirty = true;
  }

  Serial.printf(
      "[CFG] Saved MQTT %s:%u (user='%s', client='%s', sim_node1=%d)\n",
      next.mqtt_host,
      next.mqtt_port,
      next.mqtt_user,
      next.mqtt_client_id,
      next.sim_node1 ? 1 : 0);
  return true;
}

bool config_reset_mqtt() {
  return config_save_mqtt(
      DEFAULT_MQTT_HOST,
      DEFAULT_MQTT_PORT,
      DEFAULT_MQTT_USER,
      DEFAULT_MQTT_PASS,
      DEFAULT_MQTT_CLIENT_ID,
      DEFAULT_SIM_NODE1,
      false);
}

bool config_consume_mqtt_dirty() {
  bool dirty = false;
  if (g_cfgMutex != NULL && xSemaphoreTake(g_cfgMutex, portMAX_DELAY) == pdTRUE) {
    dirty = g_mqttDirty;
    g_mqttDirty = false;
    xSemaphoreGive(g_cfgMutex);
  } else {
    dirty = g_mqttDirty;
    g_mqttDirty = false;
  }
  return dirty;
}
