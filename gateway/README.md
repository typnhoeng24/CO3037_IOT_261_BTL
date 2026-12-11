# IoT Gateway (Local Control + Web Local + CoreIOT & ThingsBoard Local)

Phạm vi: **T08** (gateway local), **T10** (web điều khiển local), **T15** (đồng bộ CoreIOT), **N07** (ThingsBoard tự host).
Giao thức tuân thủ `docs/mqtt_contract.md` **v0.3** và `team_agreements_071226.md` **v3**.

## 1. Kiến trúc tổng quan

```text
ESP Sensor (SHT40 + Quạt PWM) ──(ESP-NOW)──▶ ESP#2 Hub ──(MQTT :1883)──▶ Mosquitto (mqtt_local)
                                                                                │
                                                                                ▼
                                                                         Gateway Python
                                                               ┌────────────────┼────────────────┐
                                                               ▼                ▼                ▼
                                                          SQLite WAL       Web Local        Cloud Bridge
                                                       (sync_cursor)     (FastAPI :8000)   (2 đích độc lập)
                                                                                           ├─ CoreIOT (T15)
                                                                                           └─ ThingsBoard local (N07)
```

- **Store-and-forward qua SQLite (WAL):** Mọi telemetry (`reading_id`, `temperature`, `humidity`, `applied_value`, `state`, `ts` gốc epoch ms) được lưu vào `data/gateway.db` trước; mỗi cloud có con trỏ `sync_cursor` riêng nên mất Internet không ảnh hưởng điều khiển local hay cloud còn lại.
- **Điều khiển quạt PWM (0–100%) + Lease 2 s độc lập Internet:**
  - `control_engine.py`: tắt khi $T \le \text{ctrl\_t\_on} - \text{ctrl\_hyst}$; khi chạy nội suy tuyến tính từ `min_duty = 50%` (tại `ctrl_t_on`) lên `100%` (tại `ctrl_t_max`) theo bước `5%`.
  - Gửi lệnh gia hạn lease (`ttl_s = 6`) mỗi `2 s` cho cả chế độ `auto` và `manual` khi node `online`; dừng gia hạn khi `offline`.
- **Hàng đợi lệnh 1 phần tử & Retry (`dispatcher.py`):**
  - Tối đa 1 lệnh đổi giá trị đang chờ ACK mỗi node; lệnh mới hủy retry lệnh cũ (`superseded`).
  - Lệnh đổi giá trị: chờ ACK `0.5 s`, retry tối đa `2` lần cùng `cmd_id` (xong trong `1.5 s < 2 s`).
  - Lệnh gia hạn lease: không chờ ACK, không retry, bỏ qua nếu đang có lệnh đổi giá trị, không làm trôi bảng `commands`.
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
│  ├─ control_engine.py  # Điều khiển quạt PWM tuyến tính + hysteresis + vòng gia hạn lease 2s
│  ├─ dispatcher.py      # cmd_id từ epoch giây, hàng đợi 1 phần tử/node, preemption, retry 0.5s x 2
│  ├─ cloud_bridge.py    # Gateway MQTT API (CoreIOT & ThingsBoard local)
│  └─ sync.py            # Đẩy bù (temperature, humidity, fan_duty), RPC setTarget/setMode, chống echo Shared Attr
├─ deploy/mosquitto.conf # Cấu hình Mosquitto mẫu (mở listener 1883)
├─ tools/fake_node.py    # Công cụ giả lập ESP#2 Hub + node1 (chu kỳ 2s, lease/failsafe 50%)
├─ tests/                # Bộ unit test (storage, control_engine, dispatcher, sync, api)
├─ config.example.yaml   # File cấu hình mẫu (commit)
└─ config.yaml           # File cấu hình thật có token/password (KHÔNG commit)
```

## 3. Cài đặt & chạy

```powershell
cd gateway
python -m venv .venv
.\.venv\Scripts\Activate.ps1      # Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt
Copy-Item config.example.yaml config.yaml
```

Điền `mqtt_local.password` và token của `coreiot` (hoặc chỉnh trực tiếp trên Web Local), sau đó chạy:

```powershell
cd gateway
python -m app.main
# Hoặc chạy kèm giả lập node1 theo contract v0.3 ở terminal khác:
python tools/fake_node.py --host 127.0.0.1 --port 1883 --username hub --password <pass>
```

Chạy bộ kiểm thử đơn vị:

```powershell
cd gateway
pytest -v
```

## 4. Giao diện Web Local (T10) & API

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
