# IoT Gateway (Local Control + Web Local + CoreIOT & ThingsBoard Local)
 
Phạm vi: **T08** (gateway local), **T10** (web điều khiển local), **T15** (đồng bộ CoreIOT), **N07** (ThingsBoard tự host).
Giao thức MQTT giữa ESP#2 Hub và gateway: xem [docs/mqtt_contract.md](../docs/mqtt_contract.md).
 
## 1. Kiến trúc tổng quan
 
```text
ESP Sensor (SHT40 + Quạt PWM) ──(ESP-NOW)──▶ ESP#2 Hub
                                                  │
                                              (MQTT:1883)
                                                  │
                                                  ▼
                          Gateway Python ◀── Mosquitto (mqtt_local)
                ┌────────────────┼────────────────┐
                ▼                ▼                ▼
            SQLite WAL       Web Local        Cloud Bridge
          (sync_cursor)     (FastAPI :8000)   (2 đích độc lập)
                                                  ├─ CoreIOT (T15)
                                                  └─ ThingsBoard local (N07)
```
 
- **Store-and-forward qua SQLite (WAL):** Mọi telemetry (`reading_id`, `temperature`, `humidity`, `applied_value`, `state`, `ts` gốc epoch ms) được lưu vào `data/gateway.db` trước; mỗi cloud có con trỏ `sync_cursor` riêng nên mất Internet không ảnh hưởng điều khiển local hay cloud còn lại.
- **Điều khiển quạt PWM (0–100%) độc lập Internet:**
  - `control_engine.py`: tắt khi $T \le \text{ctrl\_t\_on} - \text{ctrl\_hyst}$; khi chạy nội suy tuyến tính từ `min_duty = 50%` (tại `ctrl_t_on`) lên `100%` (tại `ctrl_t_max`) theo bước `5%`.
  - Lease có thời hạn `6 s` (`ttl_s`), được gia hạn mỗi `2 s` cho cả chế độ `auto` và `manual` khi node `online`; dừng gia hạn khi `offline`. Node không nhận lệnh quá `6 s` sẽ tự về failsafe `50%`.
- **Hàng đợi lệnh 1 phần tử & Retry (`dispatcher.py`):**
  - Tối đa 1 lệnh đổi giá trị đang chờ ACK mỗi node; lệnh mới hủy retry lệnh cũ (`superseded`).
  - Lệnh đổi giá trị: chờ ACK `0.5 s`, retry tối đa `2` lần cùng `cmd_id` (xong trong `1.5 s < 2 s`).
  - Lệnh gia hạn lease: không chờ ACK, không retry, bỏ qua nếu đang có lệnh đổi giá trị, không làm trôi bảng `commands`.
- **Phát hiện offline hai lớp:** Hub báo node `offline` sau `6 s` (3 × chu kỳ 2 s) qua topic `status`; gateway có watchdog dự phòng `8 s` (`offline_after_s`) phòng khi chính hub mất kết nối.
- **Web Local (T10):** FastAPI + WebSocket ở cổng `8000`, hoạt động 100% offline.
 
## 2. Cấu trúc thư mục
 
```text
gateway/
├─ app/
│  ├─ main.py            # Entrypoint: khởi chạy GatewayRuntime + Uvicorn (Web Local)
│  ├─ runtime.py         # Quản lý vòng đời MQTT local, các cloud, reload/reconnect nóng
│  ├─ api.py             # FastAPI REST + WebSocket (/ws)
│  ├─ web/               # Giao diện Web Local (index.html, style.css, app.js)
│  ├─ config.py          # Đọc/ghi config.yaml (không ghi đè config.example.yaml)
│  ├─ models.py          # Telemetry, Ack, Command, CommandResult, NodeStatus, ActuatorState
│  ├─ bus.py             # Event bus nội bộ (asyncio.Queue)
│  ├─ storage.py         # SQLite WAL + tự migrate schema, sync_cursor, devices, device_state, config, commands
│  ├─ mqtt_local.py      # Nhận site/+/telemetry|ack|status, hub LWT, lọc [-40, 60]°C, watchdog offline 8s
│  ├─ control_engine.py  # Điều khiển quạt PWM tuyến tính + hysteresis + vòng gia hạn lease mỗi 2s
│  ├─ dispatcher.py      # cmd_id từ epoch giây, hàng đợi 1 phần tử/node, preemption, retry 0.5s x 2
│  ├─ cloud_bridge.py    # Gateway MQTT API (CoreIOT & ThingsBoard local)
│  └─ sync.py            # Đẩy bù (temperature, humidity, fan_duty), RPC setTarget/setMode, chống echo Shared Attr
├─ deploy/
│  ├─ mosquitto.conf     # Cấu hình Mosquitto (listener 1883, bắt buộc đăng nhập)
│  └─ passwd             # File mật khẩu Mosquitto do bạn tự tạo (KHÔNG commit)
├─ tests/                # Bộ unit test (storage, control_engine, dispatcher, sync, api)
├─ requirements.txt      # Thư viện chạy gateway (đã ghim phiên bản)
├─ requirements-dev.txt  # Thêm pytest để chạy test
├─ deploy_local.py       # Script wizard tự cài đặt, cấu hình broker & khởi chạy gateway
├─ config.example.yaml   # File cấu hình mẫu (commit)
└─ config.yaml           # File cấu hình thật có token/password (KHÔNG commit)
```
 
## 3. Cài đặt 
 
Yêu cầu: **Python 3.11+**, **Mosquitto 2.x** (nếu chạy broker cục bộ trên máy). Chạy lệnh sau để vào thư mục `gateway/`:
```bash
cd gateway
```

### 3.0 Triển khai nhanh bằng script tương tác (Khuyên dùng)

Chạy script wizard tự động tạo `.venv`, cài thư viện, cho chọn **chạy Mosquitto cục bộ** (tự tạo hoặc giữ nguyên/thêm tài khoản vào `deploy/passwd`, tự sinh cấu hình broker) hoặc **dùng MQTT Broker ngoài**, sinh `config.yaml` và khởi chạy toàn bộ:

```bash
python deploy_local.py
```

Khi chạy lại sau lần đầu, script tự nhận diện cấu hình cũ để chọn **Khởi chạy ngay** hoặc **Cấu hình lại** (không bắt tạo lại `deploy/passwd` nếu không cần). Các cờ hữu ích:
- `python deploy_local.py --start-only` — chạy lại nhanh theo cấu hình đã triển khai trước đó, không hỏi menu.
- `python deploy_local.py --setup-only` — chỉ cài đặt và tạo file cấu hình, chưa khởi chạy.
- `python deploy_local.py --skip-install` — bỏ qua bước cài đặt `pip`.

Nếu muốn cài đặt thủ công từng bước, xem mục 3.1 – 3.4 bên dưới.
 
### 3.1 Cài Mosquitto
 
| Hệ điều hành | Lệnh |
|---|---|
| Windows | Tải bản cài từ [mosquitto.org/download](https://mosquitto.org/download/), thêm `C:\Program Files\Mosquitto` vào `PATH`, rồi **dừng service "Mosquitto Broker"** (Services → Stop, Startup type: Manual) để nó không chiếm cổng 1883 |
| Ubuntu/Debian | `sudo apt install mosquitto mosquitto-clients` rồi `sudo systemctl disable --now mosquitto` |
| macOS | `brew install mosquitto` |
 
Gateway dùng Mosquitto chạy bằng tay với cấu hình riêng của dự án, không dùng service hệ thống.
 
### 3.2 Môi trường Python
 
```bash
python -m venv .venv
```
 
| Windows (PowerShell) | Linux / macOS |
|---|---|
| `.\.venv\Scripts\Activate.ps1` | `source .venv/bin/activate` |
 
```bash
pip install -r requirements.txt
```
 
### 3.3 Cấu hình
 
| Windows (PowerShell) | Linux / macOS |
|---|---|
| `Copy-Item config.example.yaml config.yaml` | `cp config.example.yaml config.yaml` |
 
Tạo tài khoản Mosquitto cho gateway và hub:
 
```bash
mosquitto_passwd -c -b deploy/passwd gateway <mat-khau-gateway>
mosquitto_passwd    -b deploy/passwd hub     <mat-khau-hub>
```
 
> **Lưu ý:** cờ `-c` tạo file mới và **ghi đè** file cũ, chỉ dùng cho tài khoản đầu tiên. Thêm tài khoản sau thì bỏ `-c`.
 
Mở `config.yaml`, điền `mqtt_local.password` bằng `<mat-khau-gateway>`, nếu đặt tên tài khoản khác `gateway`, sửa luôn `mqtt_local.username` cho khớp. Hai cloud (`coreiot`, `tb_local`) mặc định tắt, chưa cần token.
 
### 3.4 Chạy
 
Mở terminal thứ 2 ở thư mục `gateway/` (thoát `.venv` (nếu có) bằng lệnh `deactivate`):
 
```bash
# Terminal 1: gateway
python -m app.main

# Terminal 2: broker
mosquitto -c deploy/mosquitto.conf -v

```
 
## 4. Bước tiếp theo (tùy chọn)
 
### 4.1 Phần cứng thật
 
1. Nạp firmware cho ESP cảm biến + quạt và ESP#2 Hub.
2. Cấu hình **Hub** trên Web Local của ESP#2: broker là IP LAN của máy chạy gateway (ví dụ `192.168.1.10` hoặc `10.28.128.10`), cổng `1883`, tài khoản `hub` / `<mat-khau-hub>`. `config.yaml` của gateway **giữ nguyên** `mqtt_local.host: 127.0.0.1`, vì gateway và Mosquitto chạy cùng một máy.
3. Mở cổng `1883` trên firewall của máy gateway (và `8000` nếu muốn xem web từ điện thoại).
 
### 4.2 CoreIOT (T15)
 
1. Trên CoreIOT, tạo một device bật **Is gateway**, sao chép Access token.
2. Trong `config.yaml`: `clouds[coreiot].enabled: true`, điền `token`. Có thể sửa trực tiếp trên Web Local, gateway tự kết nối lại.
 
### 4.3 ThingsBoard tự host (N07)
 
Chỉ bật sau khi CoreIOT chạy ổn. ThingsBoard local phải dùng cổng MQTT `1884` để không trùng Mosquitto (`1883`). Điền token vào `clouds[tb_local]` và bật `enabled: true`.

## 5. Giao diện Web Local (T10) & API

Mở trình duyệt tại **`http://127.0.0.1:8000`** (hoặc `http://<IP_GATEWAY>:8000`):

- **Kết nối hệ thống:** Trạng thái Mosquitto, `coreiot`, `tb_local`, số bản ghi chờ đẩy bù (`queue_size`), chỉnh sửa & reconnect nóng.
- **Thiết bị IoT (Nodes):** Theo dõi nhiệt độ, độ ẩm, tốc độ quạt thực tế (`applied_value` %), `reading_id`, mất gói, trạng thái `Online/Offline` và `OK / FAILSAFE`.
- **Điều khiển & Ngưỡng:** Chuyển `AUTO / MANUAL`, kéo thanh trượt quạt PWM `0–100%` (hoặc preset `0% / 50% / 75% / 100%` — tự chuyển `MANUAL` khi gửi), chỉnh `ctrl_t_on`, `ctrl_t_max`, `ctrl_hyst`.
- **Lịch sử lệnh:** 25 lệnh đổi giá trị gần nhất (`Đã áp dụng`, `Lệnh lỗi`, `Hết thời gian`, `Đã thay thế`, `Từ chối`).

| Method & Endpoint | Mô tả |
|---|---|
| `GET /` | Giao diện Web Local |
| `WS /ws` | Đẩy snapshot realtime khi có telemetry / đổi trạng thái / heartbeat |
| `GET /api/state` | Toàn bộ trạng thái gateway, kết nối, nodes, ngưỡng `ctrl_*`, lệnh gần nhất |
| `POST /api/nodes` | Thêm/cập nhật node (`{"node_id": "node2", "offline_after_s": 8}`) |
| `DELETE /api/nodes/{node_id}` | Xóa node khỏi cấu hình và DB |
| `POST /api/nodes/{node_id}/command` | Gửi lệnh quạt PWM (`{"target": 1, "value": 80}`) — tự chuyển `manual` |
| `PUT /api/nodes/{node_id}/config` | Cập nhật `mode`, `ctrl_t_on`, `ctrl_t_max`, `ctrl_hyst` |
| `PUT /api/clouds/{name}` | Cập nhật cấu hình cloud và kết nối lại |
| `PUT /api/mqtt_local` | Cập nhật cấu hình Mosquitto local và kết nối lại |
| `GET /api/commands?limit=30` | Truy vấn lịch sử lệnh đổi giá trị gần nhất |

## 6. Xử lý sự cố
 
| Hiện tượng | Nguyên nhân thường gặp |
|---|---|
| `mosquitto: command not found` (Windows) | Chưa thêm `C:\Program Files\mosquitto` vào `PATH` |
| `Address already in use` / `Only one usage of each socket address` | Service Mosquitto hệ thống vẫn chạy và chiếm cổng 1883 (mục 3.1) |
| Mosquitto báo không đọc được `deploy/passwd` | Chạy `mosquitto` ngoài thư mục `gateway/`, hoặc chưa tạo file mật khẩu (mục 3.3) |
| Gateway hoặc `fake_node` báo `Not authorized` | Sai mật khẩu, hoặc tạo tài khoản thứ hai bằng `-c` làm mất tài khoản đầu |
| `Activate.ps1 cannot be loaded` (Windows) | Chạy một lần: `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` |
| `node1` luôn Offline | `fake_node.py` (hoặc hub thật) chưa chạy, hoặc sai tài khoản `hub` |
