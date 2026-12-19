# CO3037_IOT_261_BTL: Hệ thống giám sát nhiệt – ẩm và điều khiển quạt thông minh

Hướng dẫn triển khai nhanh **IoT Local Gateway** trên máy cá nhân (Windows / Linux / macOS).

> Xem kiến trúc tổng quan, mô tả chi tiết các module của Gateway, bảng API và xử lý sự cố tại [gateway/README.md](gateway/README.md).
> Xem giao thức MQTT giữa ESP#2 Hub và Gateway tại [docs/mqtt_contract.md](docs/mqtt_contract.md).

---

## 1. Yêu cầu môi trường

- **Python 3.11+**
- **Mosquitto 2.x** — chỉ cần cài nếu muốn tự chạy MQTT Broker ngay trên máy này (không cần nếu kết nối tới MQTT Broker ngoài):
  - **Windows:** tải từ [mosquitto.org/download](https://mosquitto.org/download/), sau đó dừng service hệ thống **"Mosquitto Broker"** để tránh chiếm cổng `1883`:
    ```powershell
    # Chạy PowerShell với quyền Administrator
    Stop-Service mosquitto
    Set-Service mosquitto -StartupType Manual
    ```
  - **Ubuntu / Debian:**
    ```bash
    sudo apt install mosquitto mosquitto-clients
    sudo systemctl disable --now mosquitto
    ```
  - **macOS:**
    ```bash
    brew install mosquitto
    ```

---

## 2. Cách 1: Deploy nhanh bằng script tương tác (Khuyên dùng)

Từ thư mục gốc repo, chạy:

```bash
python gateway/deploy_local.py
```

Script tự động thực hiện trọn gói:
1. **Tạo môi trường Python:** tự tạo `gateway/.venv` và cài thư viện từ `gateway/requirements.txt`.
2. **Cấu hình MQTT Broker** theo lựa chọn của bạn:
   - **Tự chạy Mosquitto cục bộ trên máy:** tự tìm `mosquitto` / `mosquitto_passwd` (kể cả trên Windows khi chưa thêm vào `PATH`), kiểm tra xung đột cổng, hướng dẫn tạo tài khoản riêng cho **Gateway** và **ESP#2 Hub** (hỗ trợ gõ `auto` để tự sinh mật khẩu) hoặc `allow_anonymous`, rồi tự tạo `gateway/deploy/passwd` và `gateway/data/mosquitto.local.conf`.
   - **Dùng MQTT Broker ngoài:** nhập Host/IP, Port, kiểm tra nhanh kết nối TCP và nhập tài khoản (nếu có).
3. **Sinh cấu hình Gateway:** đọc [gateway/config.example.yaml](gateway/config.example.yaml), cho tùy chỉnh cổng Web Local (mặc định `8000`), danh sách `node_id` (mặc định `node1`), ngưỡng quạt mặc định và tùy chọn bật **CoreIOT** / **ThingsBoard local**, sau đó xuất ra `gateway/config.yaml`.
4. **Khởi chạy toàn bộ:** bật Mosquitto cục bộ (nếu chọn) cùng Gateway trong một cửa sổ terminal; nhấn `Ctrl+C` để dừng sạch.

### Chạy lại ở các lần sau

Chỉ cần chạy lại đúng lệnh `python gateway/deploy_local.py`:
- Script tự nhận diện cấu hình đã deploy trước đó và mở menu chọn nhanh: **Khởi chạy ngay** hoặc **Cấu hình lại**.
- Khi cấu hình lại broker cục bộ, script cho chọn **giữ nguyên `deploy/passwd` cũ**, **thêm tài khoản phụ**, hoặc **tạo mới lại toàn bộ**.

Các cờ hỗ trợ thêm:
- `python gateway/deploy_local.py --start-only` — khởi chạy ngay không hỏi menu.
- `python gateway/deploy_local.py --setup-only` — chỉ cài đặt & sinh file cấu hình, chưa chạy.
- `python gateway/deploy_local.py --skip-install` — bỏ qua bước cài đặt `pip`.

> Các file chứa bí mật và dữ liệu runtime (`gateway/config.yaml`, `gateway/deploy/passwd`, `gateway/data/*`) đều đã nằm trong `.gitignore`.

---

## 3. Cách 2: Deploy thủ công

```bash
cd gateway
python -m venv .venv

# Windows (PowerShell)
.\.venv\Scripts\Activate.ps1
# Linux / macOS
source .venv/bin/activate

pip install -r requirements.txt
```

Tạo `config.yaml` từ file mẫu và tạo tài khoản Mosquitto:

```bash
# Windows (PowerShell): Copy-Item config.example.yaml config.yaml
# Linux / macOS:        cp config.example.yaml config.yaml

mosquitto_passwd -c -b deploy/passwd gateway <mat-khau-gateway>
mosquitto_passwd    -b deploy/passwd hub     <mat-khau-hub>
```

Mở `gateway/config.yaml`, điền `mqtt_local.password` khớp `<mat-khau-gateway>`, rồi mở 2 terminal trong thư mục `gateway/`:

```bash
# Terminal 1: MQTT Broker cục bộ
mosquitto -c deploy/mosquitto.conf -v

# Terminal 2: IoT Gateway (trong .venv)
python -m app.main
```

---

## 4. Truy cập Web Local & kết nối thiết bị vào Gateway

- **Giao diện Web Local:** mở trình duyệt tại **`http://127.0.0.1:8000`** (hoặc `http://<IP_LAN_GATEWAY>:8000` từ thiết bị khác trong LAN).
- **Mở cổng Firewall** (nếu ESP#2 Hub hoặc điện thoại trong LAN không truy cập được):
  - **Windows (PowerShell Administrator):**
    ```powershell
    New-NetFirewallRule -DisplayName "IoTGateway-MQTT-1883" -Direction Inbound -Protocol TCP -LocalPort 1883 -Action Allow
    New-NetFirewallRule -DisplayName "IoTGateway-Web-8000"  -Direction Inbound -Protocol TCP -LocalPort 8000 -Action Allow
    ```
  - **Ubuntu / Debian (`ufw`):**
    ```bash
    sudo ufw allow 1883/tcp
    sudo ufw allow 8000/tcp
    ```
- **Thông số nhập trên ESP#2 Hub** (Wi-Fi SoftAP `ESP32-TRIPLE-H`, mật khẩu `12345678` → `http://192.168.4.1/settings`):
  - **Broker Host / IP:** IP LAN của máy chạy Gateway (nếu chạy Mosquitto cục bộ) hoặc IP/domain của broker ngoài.
  - **Port:** `1883` (hoặc cổng đã cấu hình).
  - **Username / Password:** tài khoản `hub` vừa tạo (để trống nếu bật `allow_anonymous`).
- **Bật đồng bộ Cloud (tùy chọn):** cấu hình trực tiếp trên Web Local (hoặc trong `gateway/config.yaml`, danh sách `clouds:`) cho đích `Core IoT` và `ThingsBoard` (`ThingsBoard` dùng cổng MQTT `1884` khi chạy cùng máy với Mosquitto `1883`).

---

## 5. Hướng dẫn build & nạp Firmware cho Hub và Node

### Yêu cầu
- **VS Code** kèm extension **PlatformIO IDE** (hoặc **PlatformIO CLI** `pio`).
- **2 board Yolo:UNO (ESP32-S3)** — 1 mạch làm **Hub (`ESP#2/`)**, 1 mạch làm **Node (thư mục gốc `./`)**.
- Cấu hình board `yolo_uno` (`[env:yolo_uno]`) đã có sẵn trong thư mục `boards/` của cả hai project. Ở lần **build đầu tiên**, PlatformIO sẽ tự động tải toolchain `espressif32` và các thư viện trong `lib_deps` (cần có Internet).

> **Lưu ý thứ tự:** Luôn build & nạp **ESP#2 Hub trước** để lấy địa chỉ MAC của Hub trên Serial Monitor, sau đó cập nhật địa chỉ MAC đó vào code Node rồi mới build & nạp cho mạch Node.

### 5.1 Build & nạp firmware cho ESP#2 Hub (`ESP#2/`)

1. **Build firmware:** Mở thư mục `ESP#2/` bằng VS Code (PlatformIO) và nhấn **Build** (biểu tượng `✓` trên thanh trạng thái), hoặc chạy bằng CLI:
   ```bash
   cd ESP#2
   pio run
   ```
   *(Lệnh trên biên dịch ra `ESP#2/.pio/build/yolo_uno/firmware.bin`; nếu cần xóa build cũ thì chạy `pio run -t clean`.)*
2. **Nạp firmware lên mạch Hub:** Cắm USB nối mạch Hub vào máy tính, nhấn **Upload** (biểu tượng `→`) trong PlatformIO hoặc chạy:
   ```bash
   pio run -t upload
   # Nếu máy có nhiều cổng COM, chỉ định cổng cụ thể:
   # pio run -t upload --upload-port COMx   (Linux/macOS: /dev/ttyACM0 hoặc /dev/ttyUSB0)
   ```
3. Mở **Serial Monitor** ở tốc độ **`115200` baud** (`pio device monitor -b 115200`, nhấn nút Reset nếu cần) và ghi lại địa chỉ MAC in ra lúc khởi động:
   ```text
   [DEFAULT] ESP32 Board MAC Address: xx:xx:xx:xx:xx:xx
   ```
4. Kết nối vào Wi-Fi SoftAP **`ESP32-TRIPLE-H`** (mật khẩu **`12345678`**), mở **`http://192.168.4.1/settings`** để nhập Wi-Fi router và thông số MQTT Broker như mục 4 (cấu hình được lưu vào NVS, giữ lại sau khi mất điện; nhấn nút **BOOT** nếu cần bật lại SoftAP). Có thể bật tùy chọn `sim_node1` trên trang `/settings` để kiểm thử khi chưa có mạch Node thật.

### 5.2 Build & nạp firmware cho ESP Node (thư mục gốc `./`)

1. Mở [src/global.cpp](src/global.cpp), sửa `broadcastAddress[]` thành **địa chỉ MAC của ESP#2 Hub** vừa lấy ở mục 5.1:
   ```cpp
   uint8_t broadcastAddress[] = {0x10, 0x20, 0xba, 0x06, 0x57, 0xc8}; // đổi sang MAC của Hub
   ```
2. *(Nếu triển khai nhiều Node)* Đổi `#define BOARD_ID` trong [include/esp_now_helper.h](include/esp_now_helper.h) (`1` → `node1`, `2` → `node2`, ...).
3. **Chọn cảm biến** trong [src/main.cpp](src/main.cpp):
   - Mặc định đang bật `sensor_RS485_task` (đọc cảm biến **SHT RS485 Modbus-RTU** thật).
   - Nếu chưa gắn cảm biến thật, comment `sensor_RS485_task` và bỏ comment `sensor_sim_task` để chạy dữ liệu giả lập nhiệt độ/độ ẩm.
4. **Chân kết nối mặc định trên Node:**
   - **Quạt PWM (`FAN_PIN`):** `GPIO 8` ([include/esp_now_helper.h](include/esp_now_helper.h)).
   - **RS485 Modbus-RTU:** `RX = GPIO 44 (D0)`, `TX = GPIO 43 (D1)` ([include/sensor_RS485.h](include/sensor_RS485.h)).
5. **Build firmware:** Mở **thư mục gốc repo** bằng VS Code (PlatformIO) và nhấn **Build** (`✓`), hoặc chạy từ thư mục gốc:
   ```bash
   pio run
   ```
   *(Biên dịch ra `.pio/build/yolo_uno/firmware.bin`; chạy `pio run -t clean` nếu cần build sạch lại.)*
6. **Nạp firmware lên mạch Node:** Cắm USB nối mạch Node, nhấn **Upload** (`→`) trong PlatformIO hoặc chạy từ thư mục gốc:
   ```bash
   pio run -t upload
   # Hoặc chỉ định cổng COM nếu cắm đồng thời cả 2 mạch:
   # pio run -t upload --upload-port COMy
   ```
7. Mở **Serial Monitor** ở tốc độ **`115200` baud** (`pio device monitor -b 115200`) để kiểm tra. Node sẽ tự quét Wi-Fi `ESP32-TRIPLE-H` để đồng bộ kênh ESP-NOW với Hub và gửi telemetry mỗi 2 giây.

---

## 6. Triển khai ThingsBoard tự host (Docker — N07)

Để tự triển khai **ThingsBoard Community Edition** bằng Docker trên máy cá nhân, xem và làm theo hướng dẫn chính thức của ThingsBoard tương ứng với hệ điều hành:

- **Linux / macOS:** https://thingsboard.io/docs/installation/docker/
- **Windows:** https://thingsboard.io/docs/installation/docker-windows/

### Lưu ý khi kết nối với Gateway trong repo này
1. **Tránh xung đột cổng MQTT `1883` giữa Mosquitto và ThingsBoard:** Cả Mosquitto local và ThingsBoard đều mặc định dùng cổng **`1883`**. Khi chạy cả hai trên cùng một máy, bạn có thể đổi cổng của **1 trong 2** dịch vụ (và giữ nguyên hoặc chọn cổng khác cho dịch vụ còn lại), miễn sao hai cổng khác nhau và khớp với cấu hình:
   - **Cách A — Đổi cổng ThingsBoard:** Giữ Mosquitto ở cổng `1883`; khi chạy Docker (hoặc trong `docker-compose.yml`), map cổng MQTT của ThingsBoard thành **`1884:1883`** rồi đặt `port: 1884` cho mục `ThingsBoard` trong `clouds:` của `gateway/config.yaml` (hoặc trên Web Local Gateway).
   - **Cách B — Đổi cổng Mosquitto:** Giữ ThingsBoard ở cổng `1883:1883`; đổi cổng Mosquitto sang cổng khác (ví dụ `1884` qua `deploy_local.py` hoặc `gateway/deploy/mosquitto.conf`), sau đó cập nhật khớp cổng đó ở `mqtt_local.port` trên Gateway, trang `/settings` của ESP#2 Hub và Firewall (lúc này mục `ThingsBoard` trong `clouds:` để `port: 1883`).
2. **Tạo Gateway Device trên ThingsBoard:** Mở giao diện ThingsBoard → **Devices** → tạo device mới và bật **Is gateway** → sao chép **Access token**.
3. **Bật đích `ThingsBoard` trên Gateway:** Cấu hình trực tiếp trên Web Local Gateway (`http://127.0.0.1:8000`) hoặc trong mục `ThingsBoard` của `clouds:` ở `gateway/config.yaml` với `enabled: true`, `host: 127.0.0.1`, `port` đúng với cổng MQTT của ThingsBoard (`1884` theo Cách A hoặc `1883` theo Cách B), `sync_config: false`, và `token` vừa sao chép.
