#include "mainserver.h"

bool led1_state = false;
bool isAPMode = true;

WebServer server(80);

static const unsigned long WIFI_RETRY_INTERVAL_MS = 15000UL;
unsigned long connect_start_ms = 0;
unsigned long last_retry_ms = 0;
bool connecting = false;
bool wifiConnectRequested = false;
unsigned long wifiConnectRequestMs = 0;
static volatile uint8_t lastWifiReason = 0;

static void onWiFiEvent(WiFiEvent_t event, WiFiEventInfo_t info)
{
  if (event == ARDUINO_EVENT_WIFI_STA_GOT_IP)
  {
    lastWifiReason = 0;
  }
  else if (event == ARDUINO_EVENT_WIFI_STA_DISCONNECTED)
  {
    lastWifiReason = info.wifi_sta_disconnected.reason;
    Serial.printf("[WiFi] STA disconnected, reason=%u\n", lastWifiReason);
  }
}

String mainPage()
{
  String led1 = led1_state ? "ON" : "OFF";

  return R"rawliteral(
  <!DOCTYPE HTML><html lang="vi">
  <head>
    <meta charset="UTF-8">
    <title>ESP#2 HUB DASHBOARD</title>
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <link rel="icon" href="data:,">
    <style>
      body { font-family: "Segoe UI", Arial, sans-serif; margin: 0; background-color: #f2f3f5; color: #222; text-align: center; }
      .topnav { overflow: hidden; background-color: #2f4468; color: white; padding: 14px 16px; }
      .topnav h3 { margin: 0; font-size: 1.4rem; }
      .content { padding: 18px; max-width: 780px; margin: 0 auto; }
      .status-bar { background: white; border-radius: 10px; padding: 12px 16px; margin-bottom: 18px; box-shadow: 0 2px 8px rgba(0,0,0,.08); display: flex; flex-wrap: wrap; gap: 10px; justify-content: space-around; font-size: 0.92rem; }
      .badge { display: inline-block; padding: 3px 10px; border-radius: 12px; font-weight: 600; font-size: 0.85rem; }
      .ok { background: #d4edda; color: #155724; }
      .warn { background: #fff3cd; color: #856404; }
      .err { background: #f8d7da; color: #721c24; }
      .cards { display: grid; grid-gap: 1.2rem; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); }
      .card { background-color: white; box-shadow: 0 2px 10px rgba(0,0,0,.09); border-radius: 10px; padding: 16px; }
      .card h4 { margin: 0 0 8px 0; font-size: 0.95rem; letter-spacing: 0.3px; }
      .reading { font-size: 2.3rem; font-weight: bold; }
      .meta { color: #777; font-size: 0.88rem; margin: 6px 0 0 0; }
      .card.temperature { color: #fd7e14; }
      .card.humidity { color: #1b78e2; }
      .card.actuator { color: #198754; }
      .controls { margin-top: 22px; }
      button {
        margin: 6px;
        background: #2f4468;
        color: #fff;
        font-weight: bold;
        border: none;
        border-radius: 20px;
        padding: 10px 20px;
        cursor: pointer;
        font-size: 0.95rem;
      }
      button:hover { opacity: 0.9; }
      #settings { background: #007bff; }
    </style>
  </head>
  <body>
    <div class="topnav">
      <h3>ESP#2 HUB DASHBOARD</h3>
    </div>
    <div class="content">
      <div class="status-bar">
        <div>Wi-Fi: <span id="wifiBadge" class="badge err">--</span> <span id="staIp"></span></div>
        <div>MQTT: <span id="mqttBadge" class="badge err">--</span> <span id="mqttBroker"></span></div>
        <div>Node1: <span id="nodeBadge" class="badge warn">--</span></div>
      </div>

      <div class="cards">
        <div class="card temperature">
          <h4>NODE1 - NHIỆT ĐỘ</h4>
          <div><span class="reading"><span id="t1">--</span> &deg;C</span></div>
          <p class="meta">Reading ID: <span id="rt1">0</span></p>
        </div>
        <div class="card humidity">
          <h4>NODE1 - ĐỘ ẨM</h4>
          <div><span class="reading"><span id="h1">--</span> %</span></div>
          <p class="meta">Reading ID: <span id="rh1">0</span></p>
        </div>
        <div class="card actuator">
          <h4>QUẠT PWM (TARGET 1)</h4>
          <div><span class="reading"><span id="fan">--</span> %</span></div>
          <p class="meta">State: <span id="nstate">--</span></p>
        </div>
      </div>

      <div class="controls">
        <button onclick="toggleLED(1)">LED1: <span id="l1">)rawliteral" + led1 + R"rawliteral(</span></button>
        <button id="settings" onclick="window.location='/settings'">Cài đặt Wi-Fi &amp; MQTT</button>
      </div>
    </div>

    <script>
      function toggleLED(id) {
        fetch('/toggle?led=' + id)
          .then(r => r.json())
          .then(json => { document.getElementById('l1').innerText = json.led1; });
      }

      function fetchSensors() {
        fetch('/sensors')
          .then(res => res.json())
          .then(d => {
            document.getElementById('t1').innerText = Number(d.t1).toFixed(1);
            document.getElementById('h1').innerText = Number(d.h1).toFixed(1);
            document.getElementById('rt1').innerText = d.rt1;
            document.getElementById('rh1').innerText = d.rt1;
            document.getElementById('fan').innerText = d.fan_duty;
            document.getElementById('nstate').innerText = d.state + (d.is_sim ? ' (SIM)' : '');

            const wb = document.getElementById('wifiBadge');
            wb.innerText = d.wifi_connected ? ('OK (CH ' + d.wifi_channel + ')') : 'Offline';
            wb.className = 'badge ' + (d.wifi_connected ? 'ok' : 'err');
            document.getElementById('staIp').innerText = d.wifi_connected ? ('(' + d.sta_ip + ')') : '';

            const mb = document.getElementById('mqttBadge');
            mb.innerText = d.mqtt_connected ? 'Connected' : 'Disconnected';
            mb.className = 'badge ' + (d.mqtt_connected ? 'ok' : 'err');
            document.getElementById('mqttBroker').innerText = '(' + d.mqtt_broker + ')';

            const nb = document.getElementById('nodeBadge');
            nb.innerText = d.node_online ? (d.is_sim ? 'Online (SIM)' : 'Online') : 'Offline';
            nb.className = 'badge ' + (d.node_online ? 'ok' : 'warn');
          })
          .catch(err => console.error('Sensor fetch error:', err));
      }

      fetchSensors();
      setInterval(fetchSensors, 2000);
    </script>
  </body>
  </html>
  )rawliteral";
}

String settingsPage()
{
  return R"rawliteral(
  <!DOCTYPE html>
  <html lang="vi">
  <head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Cài đặt Wi-Fi &amp; MQTT</title>
    <style>
      body {
        font-family: "Segoe UI", Arial, sans-serif;
        background: #f2f3f5;
        color: #222;
        margin: 0;
        padding: 18px 12px 36px 12px;
      }
      .wrap { max-width: 520px; margin: 0 auto; }
      .topbar {
        display: flex;
        align-items: center;
        justify-content: space-between;
        margin-bottom: 14px;
      }
      .topbar h2 { margin: 0; color: #2f4468; font-size: 1.3rem; }
      .card {
        background: #fff;
        border-radius: 14px;
        padding: 20px;
        margin-bottom: 16px;
        box-shadow: 0 3px 14px rgba(0,0,0,0.08);
      }
      .card h3 { margin: 0 0 12px 0; color: #2f4468; font-size: 1.05rem; }
      .status-line { font-size: 0.9rem; margin: 4px 0; }
      .badge { display: inline-block; padding: 2px 9px; border-radius: 10px; font-weight: 600; font-size: 0.82rem; }
      .ok { background: #d4edda; color: #155724; }
      .err { background: #f8d7da; color: #721c24; }
      label { display: block; font-size: 0.86rem; font-weight: 600; margin: 10px 0 4px 0; color: #444; }
      input[type=text], input[type=password], input[type=number] {
        width: 100%;
        padding: 9px 11px;
        border: 1px solid #ccd3dc;
        border-radius: 8px;
        font-size: 0.95rem;
        box-sizing: border-box;
      }
      .row { display: grid; grid-template-columns: 2fr 1fr; gap: 10px; }
      .check-row { display: flex; align-items: center; gap: 8px; margin-top: 12px; font-size: 0.9rem; }
      .check-row input { width: auto; }
      .hint { font-size: 0.8rem; color: #666; margin-top: 3px; }
      .actions { margin-top: 14px; display: flex; flex-wrap: wrap; gap: 8px; }
      button {
        background: #007bff;
        color: #fff;
        font-weight: 600;
        border: none;
        border-radius: 8px;
        padding: 10px 16px;
        cursor: pointer;
        font-size: 0.92rem;
      }
      button.secondary { background: #e9ecef; color: #2f4468; }
      button.danger { background: #dc3545; }
      button:hover { opacity: 0.92; }
      .msg { margin-top: 10px; font-size: 0.9rem; font-weight: 600; color: #155724; }
      .msg.error { color: #b02a37; }
    </style>
  </head>
  <body>
    <div class="wrap">
      <div class="topbar">
        <h2>Cài đặt ESP#2 Hub</h2>
        <button class="secondary" onclick="window.location='/'">Quay lại Dashboard</button>
      </div>

      <div class="card">
        <h3>Trạng thái hiện tại</h3>
        <div class="status-line">Wi-Fi STA: <span id="stWifi" class="badge err">--</span> <span id="stIp"></span></div>
        <div class="status-line">MQTT Broker: <span id="stMqtt" class="badge err">--</span> <span id="stMqttRc"></span></div>
      </div>

      <div class="card">
        <h3>1. Cấu hình MQTT Broker (Gateway Local)</h3>
        <form id="mqttForm">
          <div class="row">
            <div>
              <label for="mqtt_host">Broker Host / IP</label>
              <input id="mqtt_host" name="host" type="text" placeholder="192.168.1.100" required>
            </div>
            <div>
              <label for="mqtt_port">Port</label>
              <input id="mqtt_port" name="port" type="number" min="1" max="65535" value="1883" required>
            </div>
          </div>

          <label for="mqtt_user">Username</label>
          <input id="mqtt_user" name="user" type="text" placeholder="Để trống nếu broker allow_anonymous">

          <label for="mqtt_pass">Password</label>
          <input id="mqtt_pass" name="pass" type="password" placeholder="Để trống để giữ nguyên mật khẩu đã lưu">
          <div class="hint" id="mqttPassHint"></div>

          <label for="mqtt_cid">Client ID</label>
          <input id="mqtt_cid" name="client_id" type="text" placeholder="esp-hub-01">

          <label class="check-row">
            <input id="sim_node1" name="sim_node1" type="checkbox">
            <span>Giả lập node1 (chu kỳ 2s) khi chưa có mạch ESP-NOW thật</span>
          </label>

          <div class="actions">
            <button type="submit">Lưu &amp; Kết nối lại MQTT</button>
            <button type="button" class="secondary" id="resetMqttBtn">Khôi phục mặc định</button>
          </div>
          <div id="mqttMsg" class="msg"></div>
        </form>
      </div>

      <div class="card">
        <h3>2. Cấu hình Wi-Fi LAN (tự kết nối lại sau mất điện)</h3>
        <form id="wifiForm">
          <label for="wifi_ssid">Tên Wi-Fi (SSID)</label>
          <input id="wifi_ssid" name="ssid" type="text" placeholder="Tên Wi-Fi" required>

          <label for="wifi_pass">Mật khẩu Wi-Fi</label>
          <input id="wifi_pass" name="pass" type="password" placeholder="Bỏ trống nếu mạng mở hoặc giữ mật khẩu cũ">
          <div class="hint" id="wifiPassHint"></div>

          <div class="actions">
            <button type="submit">Lưu &amp; Kết nối Wi-Fi</button>
            <button type="button" class="danger" id="clearWifiBtn">Quên Wi-Fi</button>
          </div>
          <div id="wifiMsg" class="msg"></div>
        </form>
      </div>
    </div>

    <script>
      let formInitialized = false;

      function updateStatusUI(cfg) {
        const sw = document.getElementById('stWifi');
        sw.innerText = cfg.wifi_connected ? ('Đã kết nối (CH ' + cfg.wifi_channel + ')') : 'Chưa kết nối';
        sw.className = 'badge ' + (cfg.wifi_connected ? 'ok' : 'err');
        document.getElementById('stIp').innerText = cfg.wifi_connected
          ? ('IP: ' + cfg.sta_ip)
          : (cfg.wifi_last_reason ? ('(reason=' + cfg.wifi_last_reason + ')') : '');

        const sm = document.getElementById('stMqtt');
        sm.innerText = cfg.mqtt_connected ? 'Đã kết nối' : 'Chưa kết nối';
        sm.className = 'badge ' + (cfg.mqtt_connected ? 'ok' : 'err');
        document.getElementById('stMqttRc').innerText =
          cfg.mqtt_connected ? ('(' + cfg.mqtt_host + ':' + cfg.mqtt_port + ')') : ('(rc=' + cfg.mqtt_state + ')');
      }

      function loadConfig(forceFill) {
        fetch('/api/config')
          .then(r => r.json())
          .then(cfg => {
            updateStatusUI(cfg);
            if (!formInitialized || forceFill) {
              formInitialized = true;
              document.getElementById('wifi_ssid').value = cfg.wifi_ssid || '';
              document.getElementById('wifiPassHint').innerText = cfg.wifi_ssid
                ? (cfg.wifi_has_pass ? 'Đã lưu Wi-Fi + mật khẩu trong NVS (tự nối lại sau mất điện).' : 'Đã lưu Wi-Fi mạng mở trong NVS.')
                : 'Chưa lưu Wi-Fi trong NVS.';

              document.getElementById('mqtt_host').value = cfg.mqtt_host || '';
              document.getElementById('mqtt_port').value = cfg.mqtt_port || 1883;
              document.getElementById('mqtt_user').value = cfg.mqtt_user || '';
              document.getElementById('mqtt_pass').value = '';
              document.getElementById('mqtt_cid').value = cfg.mqtt_client_id || 'esp-hub-01';
              document.getElementById('sim_node1').checked = !!cfg.sim_node1;
              document.getElementById('mqttPassHint').innerText = cfg.mqtt_has_pass
                ? 'Đã có mật khẩu MQTT trong NVS (để trống nếu không đổi).'
                : 'Chưa đặt mật khẩu MQTT.';
            }
          })
          .catch(err => console.error('Config load error:', err));
      }

      document.getElementById('mqttForm').onsubmit = function(e) {
        e.preventDefault();
        const body = new URLSearchParams();
        body.set('host', document.getElementById('mqtt_host').value.trim());
        body.set('port', document.getElementById('mqtt_port').value.trim());
        body.set('user', document.getElementById('mqtt_user').value.trim());
        body.set('pass', document.getElementById('mqtt_pass').value);
        body.set('client_id', document.getElementById('mqtt_cid').value.trim());
        body.set('sim_node1', document.getElementById('sim_node1').checked ? '1' : '0');

        const msgEl = document.getElementById('mqttMsg');
        msgEl.className = 'msg';
        msgEl.innerText = 'Đang lưu cấu hình MQTT...';

        fetch('/api/mqtt', { method: 'POST', body: body })
          .then(async r => ({ ok: r.ok, text: await r.text() }))
          .then(res => {
            msgEl.className = res.ok ? 'msg' : 'msg error';
            msgEl.innerText = res.text;
            if (res.ok) {
              document.getElementById('mqtt_pass').value = '';
              setTimeout(() => loadConfig(true), 800);
            }
          })
          .catch(() => {
            msgEl.className = 'msg error';
            msgEl.innerText = 'Lỗi gửi yêu cầu lưu MQTT.';
          });
      };

      document.getElementById('resetMqttBtn').onclick = function() {
        const msgEl = document.getElementById('mqttMsg');
        fetch('/api/mqtt/reset', { method: 'POST' })
          .then(async r => ({ ok: r.ok, text: await r.text() }))
          .then(res => {
            msgEl.className = res.ok ? 'msg' : 'msg error';
            msgEl.innerText = res.text;
            loadConfig(true);
          });
      };

      document.getElementById('wifiForm').onsubmit = function(e) {
        e.preventDefault();
        const body = new URLSearchParams();
        body.set('ssid', document.getElementById('wifi_ssid').value.trim());
        body.set('pass', document.getElementById('wifi_pass').value);

        const msgEl = document.getElementById('wifiMsg');
        msgEl.className = 'msg';
        msgEl.innerText = 'Đang lưu và kết nối Wi-Fi...';

        fetch('/api/wifi', { method: 'POST', body: body })
          .then(async r => ({ ok: r.ok, text: await r.text() }))
          .then(res => {
            msgEl.className = res.ok ? 'msg' : 'msg error';
            msgEl.innerText = res.text;
            if (res.ok) {
              document.getElementById('wifi_pass').value = '';
              setTimeout(() => loadConfig(true), 1200);
            }
          })
          .catch(() => {
            msgEl.className = 'msg error';
            msgEl.innerText = 'Lỗi gửi yêu cầu Wi-Fi.';
          });
      };

      document.getElementById('clearWifiBtn').onclick = function() {
        const msgEl = document.getElementById('wifiMsg');
        fetch('/api/wifi/clear', { method: 'POST' })
          .then(async r => ({ ok: r.ok, text: await r.text() }))
          .then(res => {
            msgEl.className = res.ok ? 'msg' : 'msg error';
            msgEl.innerText = res.text;
            loadConfig(true);
          });
      };

      loadConfig(true);
      setInterval(() => loadConfig(false), 2000);
    </script>
  </body>
  </html>
  )rawliteral";
}

// ========== Handlers ==========
void handleRoot() { server.send(200, "text/html", mainPage()); }

void handleSensors()
{
  HubNodeView node1;
  mqtt_get_node1_view(node1);

  HubConfig cfg;
  config_get(cfg);

  bool wifiOk = (WiFi.status() == WL_CONNECTED);
  String brokerStr = String(cfg.mqtt_host) + ":" + String(cfg.mqtt_port);

  JSONVar payload;
  payload["t1"] = node1.temp;
  payload["h1"] = node1.hum;
  payload["rt1"] = (unsigned long)node1.reading_id;
  payload["fan_duty"] = (int)node1.applied_value;
  payload["state"] = String(node1.state);
  payload["node_online"] = node1.online;
  payload["is_sim"] = node1.is_sim;
  payload["wifi_connected"] = wifiOk;
  payload["sta_ip"] = wifiOk ? WiFi.localIP().toString() : "";
  payload["wifi_channel"] = (int)WiFi.channel();
  payload["wifi_last_reason"] = (int)lastWifiReason;
  payload["mqtt_connected"] = mqtt_is_connected();
  payload["mqtt_broker"] = brokerStr;

  server.send(200, "application/json", JSON.stringify(payload));
}

void handleToggle()
{
  int led = server.arg("led").toInt();
  if (led == 1)
  {
    led1_state = !led1_state;
    digitalWrite(LED1_PIN, led1_state ? HIGH : LOW);
  }

  JSONVar payload;
  payload["led1"] = led1_state ? "ON" : "OFF";
  server.send(200, "application/json", JSON.stringify(payload));
}

void handleSettings() { server.send(200, "text/html", settingsPage()); }

void handleGetConfig()
{
  HubConfig cfg;
  config_get(cfg);

  bool wifiOk = (WiFi.status() == WL_CONNECTED);

  JSONVar payload;
  payload["wifi_ssid"] = String(cfg.wifi_ssid);
  payload["wifi_has_pass"] = (strlen(cfg.wifi_pass) > 0);
  payload["mqtt_host"] = String(cfg.mqtt_host);
  payload["mqtt_port"] = (int)cfg.mqtt_port;
  payload["mqtt_user"] = String(cfg.mqtt_user);
  payload["mqtt_has_pass"] = (strlen(cfg.mqtt_pass) > 0);
  payload["mqtt_client_id"] = String(cfg.mqtt_client_id);
  payload["sim_node1"] = cfg.sim_node1;
  payload["wifi_connected"] = wifiOk;
  payload["sta_ip"] = wifiOk ? WiFi.localIP().toString() : "";
  payload["wifi_channel"] = (int)WiFi.channel();
  payload["wifi_last_reason"] = (int)lastWifiReason;
  payload["mqtt_connected"] = mqtt_is_connected();
  payload["mqtt_state"] = mqtt_last_state();

  server.send(200, "application/json", JSON.stringify(payload));
}

static void startWifiConnectWithConfig(const String &newSsid, const String &newPass, bool keepPassIfEmpty)
{
  if (!config_save_wifi(newSsid, newPass, keepPassIfEmpty)) {
    server.send(400, "text/plain; charset=utf-8", "SSID không hợp lệ.");
    return;
  }

  HubConfig cfg;
  config_get(cfg);
  wifi_ssid = String(cfg.wifi_ssid);
  wifi_password = String(cfg.wifi_pass);

  server.send(200, "text/plain; charset=utf-8", "Đã lưu Wi-Fi vào NVS. Đang kết nối...");
  // Đợi gói HTTP 200 gửi xong về trình duyệt rồi mới đổi cấu hình Wi-Fi STA
  wifiConnectRequested = true;
  wifiConnectRequestMs = millis();
}

void handleConnect()
{
  startWifiConnectWithConfig(server.arg("ssid"), server.arg("pass"), false);
}

void handleSaveWifi()
{
  HubConfig cur;
  config_get(cur);
  String reqSsid = server.arg("ssid");
  reqSsid.trim();
  bool sameSsid = reqSsid.equals(cur.wifi_ssid);
  startWifiConnectWithConfig(reqSsid, server.arg("pass"), sameSsid);
}

void handleClearWifi()
{
  config_clear_wifi();
  wifi_ssid = "";
  wifi_password = "";
  connecting = false;
  wifiConnectRequested = false;
  isWifiConnected = false;
  lastWifiReason = 0;
  WiFi.setAutoReconnect(false);
  WiFi.disconnect(false, false);
  server.send(200, "text/plain; charset=utf-8", "Đã xóa Wi-Fi khỏi NVS và ngắt STA.");
}

void handleSaveMqtt()
{
  String host = server.arg("host");
  long portVal = server.arg("port").toInt();
  String user = server.arg("user");
  String pass = server.arg("pass");
  String clientId = server.arg("client_id");
  bool simNode1 = (server.arg("sim_node1") == "1" || server.arg("sim_node1") == "true");

  host.trim();
  if (host.isEmpty()) {
    server.send(400, "text/plain; charset=utf-8", "Broker Host / IP không được để trống.");
    return;
  }
  if (portVal < 1 || portVal > 65535) {
    server.send(400, "text/plain; charset=utf-8", "Port MQTT phải nằm trong khoảng 1..65535.");
    return;
  }

  if (!config_save_mqtt(host, (uint16_t)portVal, user, pass, clientId, simNode1, true)) {
    server.send(500, "text/plain; charset=utf-8", "Không thể lưu cấu hình MQTT vào NVS.");
    return;
  }

  server.send(200, "text/plain; charset=utf-8", "Đã lưu MQTT vào NVS và đang kết nối lại broker...");
}

void handleResetMqtt()
{
  if (!config_reset_mqtt()) {
    server.send(500, "text/plain; charset=utf-8", "Không thể khôi phục cấu hình MQTT mặc định.");
    return;
  }
  server.send(200, "text/plain; charset=utf-8", "Đã khôi phục cấu hình MQTT mặc định và kết nối lại.");
}

// ========== WiFi ==========
void setupServer()
{
  server.on("/", HTTP_GET, handleRoot);
  server.on("/sensors", HTTP_GET, handleSensors);
  server.on("/toggle", HTTP_GET, handleToggle);
  server.on("/settings", HTTP_GET, handleSettings);
  server.on("/connect", HTTP_GET, handleConnect);
  server.on("/api/config", HTTP_GET, handleGetConfig);
  server.on("/api/wifi", HTTP_POST, handleSaveWifi);
  server.on("/api/wifi/clear", HTTP_POST, handleClearWifi);
  server.on("/api/mqtt", HTTP_POST, handleSaveMqtt);
  server.on("/api/mqtt/reset", HTTP_POST, handleResetMqtt);
  server.begin();
}

void startAP()
{
  WiFi.mode(WIFI_AP_STA);
  WiFi.softAP(ssid.c_str(), password.c_str());
  Serial.print("AP IP address: ");
  Serial.println(WiFi.softAPIP());
  isAPMode = true;
}

void connectToWiFi()
{
  WiFi.mode(WIFI_AP_STA);
  WiFi.persistent(false);
  // Ngắt phiên STA đang dở (nếu có) trước khi gọi WiFi.begin() để tránh lỗi
  // "E wifi:sta is connecting, cannot set config" trên ESP-IDF.
  WiFi.setAutoReconnect(false);
  WiFi.disconnect(false, false);
  vTaskDelay(pdMS_TO_TICKS(100));

  lastWifiReason = 0;
  WiFi.setAutoReconnect(true);
  WiFi.setSleep(false);
  if (wifi_password.isEmpty())
  {
    WiFi.begin(wifi_ssid.c_str());
  }
  else
  {
    WiFi.begin(wifi_ssid.c_str(), wifi_password.c_str());
  }
  WiFi.setSleep(false);
  Serial.print("Connecting to: ");
  Serial.println(wifi_ssid.c_str());
}

// ========== Main task ==========
void main_server_task(void *pvParameters)
{
  pinMode(HUB_BOOT_PIN, INPUT_PULLUP);
  pinMode(LED1_PIN, OUTPUT);
  digitalWrite(LED1_PIN, LOW);

  WiFi.onEvent(onWiFiEvent);

  // Giữ SoftAP bật ở WIFI_AP_STA để sensor node tự dò kênh Wi-Fi (mục 1.10) và mở trang cấu hình
  startAP();
  setupServer();

  // Tự động kết nối lại Wi-Fi đã lưu trong NVS ngay sau khi có điện lại
  HubConfig cfg;
  config_get(cfg);
  if (strlen(cfg.wifi_ssid) > 0)
  {
    wifi_ssid = String(cfg.wifi_ssid);
    wifi_password = String(cfg.wifi_pass);
    connecting = true;
    connect_start_ms = millis();
    last_retry_ms = connect_start_ms;
    connectToWiFi();
  }

  while (1)
  {
    server.handleClient();

    // Nút BOOT đảm bảo bật lại SoftAP khi cần cấu hình
    if (digitalRead(HUB_BOOT_PIN) == LOW)
    {
      vTaskDelay(pdMS_TO_TICKS(100));
      if (digitalRead(HUB_BOOT_PIN) == LOW)
      {
        startAP();
      }
    }

    unsigned long now = millis();

    // Thực hiện kết nối Wi-Fi mới sau khi HTTP 200 đã gửi về trình duyệt (~150 ms)
    if (wifiConnectRequested && (now - wifiConnectRequestMs >= 150UL))
    {
      wifiConnectRequested = false;
      connecting = true;
      connect_start_ms = now;
      last_retry_ms = now;
      connectToWiFi();
    }

    bool connectedNow = (WiFi.status() == WL_CONNECTED);

    if (connecting)
    {
      if (connectedNow)
      {
        Serial.print("STA IP address: ");
        Serial.println(WiFi.localIP());
        Serial.printf("Wi-Fi channel: %ld\n", (long)WiFi.channel());
        isWifiConnected = true;
        xSemaphoreGive(xBinarySemaphoreInternet);
        connecting = false;
      }
      else if (now - connect_start_ms > 15000UL)
      {
        Serial.printf("[WiFi] Ket noi chua thanh cong (reason=%u), giu AP va se tu thu lai...\n", lastWifiReason);
        // Dừng phiên đang treo để lần thử sau hoặc người dùng đổi SSID không bị "sta is connecting"
        WiFi.setAutoReconnect(false);
        WiFi.disconnect(false, false);
        connecting = false;
        last_retry_ms = now;
      }
    }
    else
    {
      if (connectedNow && !isWifiConnected)
      {
        Serial.print("[WiFi] Da tu ket noi lai! STA IP: ");
        Serial.println(WiFi.localIP());
        Serial.printf("Wi-Fi channel: %ld\n", (long)WiFi.channel());
        xSemaphoreGive(xBinarySemaphoreInternet);
      }
      isWifiConnected = connectedNow;

      // Nếu mất điện cả nhà (ESP bật nhanh hơn router) hoặc rớt Wi-Fi, tự thử nối lại định kỳ mỗi 15s
      if (!connectedNow && !wifi_ssid.isEmpty() && (now - last_retry_ms >= WIFI_RETRY_INTERVAL_MS))
      {
        Serial.printf("[WiFi] Thu ket noi lai '%s'...\n", wifi_ssid.c_str());
        connecting = true;
        connect_start_ms = now;
        last_retry_ms = now;
        connectToWiFi();
      }
    }

    vTaskDelay(pdMS_TO_TICKS(10));
  }
}
