#include "mainserver.h"

bool led1_state = false;
bool isAPMode = true;

WebServer server(80);

unsigned long connect_start_ms = 0;
bool connecting = false;

String mainPage()
{
  String led1 = led1_state ? "ON" : "OFF";

  return R"rawliteral(
  <!DOCTYPE HTML><html>
  <head>
    <meta charset="UTF-8">
    <title>ESP-NOW DASHBOARD</title>
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <link rel="stylesheet" href="https://use.fontawesome.com/releases/v5.7.2/css/all.css" integrity="sha384-fnmOCqbTlWIlj8LyTjo7mOUStjsKC4pOpQbqyi7RrhN7udi9RwhKkMHpvLbHG9Sr" crossorigin="anonymous">
    <link rel="icon" href="data:,">
    <style>
      html {font-family: Arial; display: inline-block; text-align: center;}
      p { font-size: 1.2rem;}
      body { margin: 0; background-color: #f2f3f5; }
      .topnav { overflow: hidden; background-color: #2f4468; color: white; font-size: 1.7rem; }
      .content { padding: 20px; }
      .card { background-color: white; box-shadow: 2px 2px 12px 1px rgba(140,140,140,.5); border-radius: 8px; padding: 10px; }
      .cards { max-width: 700px; margin: 0 auto; display: grid; grid-gap: 2rem; grid-template-columns: repeat(auto-fit, minmax(300px, 1fr)); }
      .reading { font-size: 2.8rem; }
      .packet { color: #bebebe; }
      .card.temperature { color: #fd7e14; }
      .card.humidity { color: #1b78e2; }
      .controls { margin-top: 25px; }
      button {
        margin: 8px;
        background: #2f4468;
        color: #fff;
        font-weight: bold;
        border: none;
        border-radius: 20px;
        padding: 10px 20px;
        cursor: pointer;
        font-size: 1rem;
      }
      button:hover { opacity: 0.9; }
      #settings { background: #007bff; }
    </style>
  </head>
  <body>
    <div class="topnav">
      <h3>ESP-NOW DASHBOARD</h3>
    </div>
    <div class="content">
      <div class="cards">
        <div class="card temperature">
          <h4><i class="fas fa-thermometer-half" style="color:#059e8a;"></i> BOARD #1 - TEMPERATURE</h4>
          <p><span class="reading"><span id="t1">--</span> &deg;C</span></p>
          <p class="packet">Reading ID: <span id="rt1">0</span></p>
        </div>
        <div class="card humidity">
          <h4><i class="fas fa-tint" style="color:#00add6;"></i> BOARD #1 - HUMIDITY</h4>
          <p><span class="reading"><span id="h1">--</span> &percnt;</span></p>
          <p class="packet">Reading ID: <span id="rh1">0</span></p>
        </div>
      </div>

      <div class="controls">
        <button onclick='toggleLED(1)'>💡 LED1: <span id="l1">)rawliteral" + led1 + R"rawliteral(</span></button>
        <button id="settings" onclick="window.location='/settings'">⚙️ Cài đặt Wi-Fi</button>
      </div>
    </div>

    <script>
      function toggleLED(id) {
        fetch('/toggle?led=' + id)
          .then(response => response.json())
          .then(json => {
            document.getElementById('l1').innerText = json.led1;
          });
      }

      function fetchSensors() {
        fetch('/sensors')
          .then(res => res.json())
          .then(d => {
            document.getElementById('t1').innerText  = Number(d.t1).toFixed(1);
            document.getElementById('h1').innerText  = Number(d.h1).toFixed(1);
            document.getElementById('rt1').innerText = d.rt1;
            document.getElementById('rh1').innerText = d.rt1;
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
    <title>Wi-Fi Settings</title>
    <style>
      body {
        font-family: "Segoe UI", Arial, sans-serif;
        background: #f2f3f5;
        color: #333;
        text-align: center;
        margin: 0;
        height: 100vh;
        display: flex;
        flex-direction: column;
        align-items: center;
        justify-content: center;
      }
      .container {
        background: linear-gradient(135deg, #1e90ff, #00bfff);
        padding: 35px 45px;
        border-radius: 20px;
        box-shadow: 0 4px 25px rgba(0,0,0,0.15);
        width: 90%;
        max-width: 400px;
        color: #f2f3f5;
      }
      h1 { font-size: 1.8em; margin-bottom: 20px; }
      input[type=text], input[type=password] {
        width: 100%;
        padding: 10px;
        border: none;
        border-radius: 10px;
        font-size: 1em;
        box-sizing: border-box;
        margin-bottom: 15px;
        outline: none;
      }
      button {
        margin-top: 10px;
        background: #00ffcc;
        color: #000;
        font-weight: bold;
        border: none;
        border-radius: 25px;
        padding: 10px 20px;
        cursor: pointer;
        font-size: 1em;
      }
      #back { background: #f2f3f5; color: #007bff; margin-left: 5px; }
      #msg { margin-top: 10px; font-weight: 500; }
    </style>
  </head>
  <body>
    <div class="container">
      <h1>⚙️ Cấu hình Wi-Fi</h1>
      <form id="wifiForm">
        <input name="ssid" id="ssid" type="text" placeholder="Tên Wi-Fi (SSID)" required><br>
        <input name="password" id="pass" type="password" placeholder="Mật khẩu (bỏ trống nếu không có)"><br><br>
        <button type="submit">Kết nối</button>
        <button type="button" id="back" onclick="window.location='/'">Quay lại</button>
      </form>
      <div id="msg"></div>
    </div>

    <script>
      document.getElementById('wifiForm').onsubmit = function(e){
        e.preventDefault();
        let ssid = document.getElementById('ssid').value;
        let pass = document.getElementById('pass').value;
        fetch('/connect?ssid='+encodeURIComponent(ssid)+'&pass='+encodeURIComponent(pass))
          .then(r=>r.text())
          .then(msg=>{
            document.getElementById('msg').innerText = msg;
          });
      };
    </script>
  </body>
  </html>
  )rawliteral";
}

// ========== Handlers ==========
void handleRoot() { server.send(200, "text/html", mainPage()); }

void handleSensors()
{
  telemetry_pkt_t t1;
  bool on1 = false;
  JSONVar payload;
  if (getNodeSnapshot(1, t1, on1)) {
    payload["t1"]  = t1.temp;
    payload["h1"]  = t1.hum;
    payload["rt1"] = (unsigned long)t1.reading_id;
  }
  payload["online1"] = on1;
  server.send(200, "application/json", JSON.stringify(payload));
}

void handleToggle()
{
  int led = server.arg("led").toInt();
  if (led == 1)
  {
    led1_state = !led1_state;
    digitalWrite(LED1_PIN, led1_state);
  }

  JSONVar payload;
  payload["led1"] = led1_state ? "ON" : "OFF";
  server.send(200, "application/json", JSON.stringify(payload));
}

void handleSettings() { server.send(200, "text/html", settingsPage()); }

void handleConnect()
{
  wifi_ssid = server.arg("ssid");
  wifi_password = server.arg("pass");
  server.send(200, "text/plain", "Connecting....");
  isAPMode = false;
  connecting = true;
  connect_start_ms = millis();
  connectToWiFi();
}

// ========== WiFi ==========
void setupServer()
{
  server.on("/", HTTP_GET, handleRoot);
  server.on("/sensors", HTTP_GET, handleSensors);
  server.on("/toggle", HTTP_GET, handleToggle);
  server.on("/settings", HTTP_GET, handleSettings);
  server.on("/connect", HTTP_GET, handleConnect);
  server.begin();
}

void startAP()
{
  WiFi.mode(WIFI_AP_STA);
  WiFi.softAP(ssid.c_str(), password.c_str());
  Serial.print("AP IP address: ");
  Serial.println(WiFi.softAPIP());
  isAPMode = true;
  connecting = false;
}

void connectToWiFi()
{
  WiFi.mode(WIFI_AP_STA);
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
  pinMode(BOOT_PIN, INPUT_PULLUP);
  pinMode(LED1_PIN, OUTPUT);

  startAP();
  setupServer();

  while (1)
  {
    server.handleClient();

    // BOOT Button to switch back to AP Mode
    if (digitalRead(BOOT_PIN) == LOW)
    {
      vTaskDelay(pdMS_TO_TICKS(100));
      if (digitalRead(BOOT_PIN) == LOW)
      {
        if (!isAPMode)
        {
          startAP();
        }
      }
    }

    // STA Mode connection check
    if (connecting)
    {
      if (WiFi.status() == WL_CONNECTED)
      {
        Serial.print("STA IP address: ");
        Serial.println(WiFi.localIP());
        isWifiConnected = true;

        xSemaphoreGive(xBinarySemaphoreInternet);

        isAPMode = false;
        connecting = false;
      }
      else if (millis() - connect_start_ms > 10000)
      {
        Serial.println("WiFi connect failed! Back to AP.");
        startAP();
      }
    }

    vTaskDelay(pdMS_TO_TICKS(10));
  }
}