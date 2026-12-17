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
- **Bật đồng bộ Cloud (tùy chọn):** cấu hình trực tiếp trên Web Local (hoặc trong `gateway/config.yaml`) mục `coreiot` / `tb_local` (`tb_local` dùng cổng MQTT `1884` để không trùng Mosquitto `1883`).
