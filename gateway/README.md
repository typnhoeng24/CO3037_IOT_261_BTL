# IoT Gateway (Local Control + Web Local + ThingsBoard Local & CoreIOT)

Phạm vi: **T08** (gateway local), **T10** (web điều khiển local), **T15** (đồng bộ CoreIOT), **N07** (ThingsBoard tự host).

## 1. Kiến trúc tổng quan

```text
ESP Sensor ──(ESP-NOW)──▶ ESP#2 Hub ──(MQTT :1883)──▶ Mosquitto (mqtt_local)
                                                            │
                                                            ▼
                                                     Gateway Python
                                           ┌────────────────┼────────────────┐
                                           ▼                ▼                ▼
                                      SQLite WAL       Web Local        Cloud Bridge
                                   (sync_cursor)     (FastAPI :8000)   (2 đích độc lập)
                                                                       ├─ ThingsBoard local
                                                                       └─ CoreIOT
```

- **Store-and-forward qua SQLite (WAL):** Mọi telemetry được lưu vào `data/gateway.db` trước; mỗi cloud có con trỏ `sync_cursor` riêng nên một cloud mất kết nối không ảnh hưởng cloud còn lại hay điều khiển local.
- **Điều khiển local độc lập Internet:** `control_engine.py` (hysteresis + `min_switch_interval_s`) và `dispatcher.py` (ACK + retry cùng `cmd_id` + timeout) chạy hoàn toàn trên event loop nội bộ.
- **Web Local (T10):** FastAPI + WebSocket chạy chung tiến trình với Gateway ở cổng `8000`, giao diện HTML/CSS/JS thuần hoạt động 100% offline.

## 2. Cấu trúc thư mục

```text
gateway/
├─ app/
│  ├─ main.py            # Entrypoint: khởi chạy GatewayRuntime + Uvicorn (Web Local)
│  ├─ runtime.py         # Quản lý vòng đời MQTT local, các cloud, reload/reconnect nóng
│  ├─ api.py             # FastAPI REST + WebSocket (/ws)
│  ├─ web/               # Giao diện Web Local (index.html, style.css, app.js)
│  ├─ config.py          # Đọc/ghi config.yaml (không ghi đè config.example.yaml)
│  ├─ models.py          # Telemetry, Ack, Command, NodeStatus, ActuatorState
│  ├─ bus.py             # Event bus nội bộ (asyncio.Queue)
│  ├─ storage.py         # SQLite WAL, sync_cursor, devices, device_state, config, commands
│  ├─ mqtt_local.py      # Nhận site/+/telemetry|ack|status, hub LWT, watchdog offline
│  ├─ control_engine.py  # Luật hysteresis, vùng chết, chống bật/tắt liên tục
│  ├─ dispatcher.py      # Quản lý cmd_id, chờ ACK, thử lại, ghi log commands
│  ├─ cloud_bridge.py    # Gateway MQTT API (dùng chung ThingsBoard local & CoreIOT)
│  └─ sync.py            # Đẩy bù theo con trỏ, RPC, shared attributes, heartbeat
├─ deploy/mosquitto.conf # Cấu hình Mosquitto mẫu (mở listener 1883)
├─ tools/fake_node.py    # Công cụ giả lập ESP#2 Hub + sensor node
├─ tests/                # Bộ unit test (storage, control_engine, dispatcher, sync, api)
├─ config.example.yaml   # File cấu hình mẫu (commit)
└─ config.yaml           # File cấu hình thật có token/password (KHÔNG commit)
```

## 3. Cài đặt & chạy trên máy cá nhân (Windows / Linux)

```powershell
cd gateway
python -m venv .venv
.\.venv\Scripts\Activate.ps1      # Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt
Copy-Item config.example.yaml config.yaml
```

Mở `gateway/config.yaml` (đã có trong `.gitignore`, **không commit**) để điền `mqtt_local.password`, cổng & token của `tb_local` / `coreiot` (hoặc điền trực tiếp qua giao diện Web Local ở bước dưới).

Khởi chạy Gateway + Web Local:

```powershell
cd gateway
python -m app.main
# Tùy chọn khác:
python -m app.main --config config.yaml --log-level DEBUG
python -m app.main --no-web       # tắt giao diện web local nếu chỉ chạy headless
```

## 4. Giao diện Web Local (T10)

Mở trình duyệt tại **`http://127.0.0.1:8000`** (hoặc `http://<IP_GATEWAY>:8000` từ máy khác trong LAN):

- **Kết nối hệ thống:** Xem trạng thái online/offline của Mosquitto, `tb_local`, `coreiot` và số bản ghi đang chờ đẩy bù (`queue_size`). Bấm **Chỉnh sửa & Kết nối lại** để đổi host, port, token, TLS, `sync_config` mà không cần khởi động lại gateway (token luôn được che trên API GET và tự lưu vào `config.yaml`).
- **Thiết bị IoT (Nodes):** Thêm/xóa node, theo dõi nhiệt độ, độ ẩm, `seq`, số gói mất (`lost_total`) realtime qua WebSocket `/ws`.
- **Điều khiển & Ngưỡng:** Chuyển chế độ `AUTO / MANUAL`, bấm bật/tắt từng `target` (đi qua `dispatcher`, hiện kết quả ACK và độ trễ `ms`), chỉnh ngưỡng `temp_high`, `temp_low`, `hum_low`, `hum_high` (tự động báo `applied_*` lên cloud có `sync_config: true`).
- **Lịch sử lệnh gần nhất:** Hiển thị 25 lệnh gần nhất từ bảng `commands` (ID, node, target, nguồn, trạng thái, số lần thử lại, độ trễ).

### Danh sách API của Web Local

| Method & Endpoint | Mô tả |
|---|---|
| `GET /` | Giao diện Web Local |
| `WS /ws` | Đẩy snapshot realtime khi có telemetry / đổi trạng thái / heartbeat |
| `GET /api/state` | Lấy toàn bộ trạng thái gateway, kết nối, nodes, ngưỡng, lệnh gần nhất |
| `POST /api/nodes` | Thêm/cập nhật node (`{"node_id": "node2", "offline_after_s": 15}`) |
| `DELETE /api/nodes/{node_id}` | Xóa node khỏi cấu hình và DB |
| `POST /api/nodes/{node_id}/command` | Gửi lệnh thủ công qua `dispatcher` (`{"target": 1, "value": 1}`) |
| `PUT /api/nodes/{node_id}/config` | Cập nhật `mode` và các ngưỡng `temp_high/low`, `hum_high/low` |
| `PUT /api/clouds/{name}` | Cập nhật cấu hình cloud (`tb_local` / `coreiot`) và kết nối lại |
| `PUT /api/mqtt_local` | Cập nhật cấu hình Mosquitto local và kết nối lại |
| `GET /api/commands?limit=30` | Truy vấn danh sách lệnh gần nhất |

## 
