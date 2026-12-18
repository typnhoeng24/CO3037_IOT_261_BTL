# CoreIOT Platform & Mock Gateway (`coreiot/`)

Phân hệ nền tảng đám mây trên **CoreIOT** (`app.coreiot.io`, nền tảng ThingsBoard) cho hệ thống giám sát nhiệt độ, độ ẩm và tự động điều khiển quạt. Thư mục này bao gồm cấu hình xuất từ CoreIOT (Dashboard, RuleChain, Device Profile), bộ script TBEL, công cụ giả lập Gateway bằng Python (Mock Gateway) phục vụ kiểm thử độc lập và bộ unit test tự động.

---

## 1. Cấu trúc thư mục

```text
coreiot/
├── .gitignore                            # Chặn .env, __pycache__, .pytest_cache, *.log
├── README.md                             # Tài liệu tổng quan và hướng dẫn sử dụng
├── dashboard.json                        # Cấu hình Dashboard giám sát & điều khiển (T11)
├── rulechain.json                        # Cấu hình RuleChain xử lý dữ liệu & đồng bộ (T12)
├── device_profile.json                   # Cấu hình Device Profile & Alarm Rules (T13)
├── mock_gateway/
│   ├── .env.example                      # Mẫu biến môi trường kết nối CoreIOT
│   ├── requirements.txt                  # Thư viện Python (paho-mqtt, python-dotenv, pytest)
│   ├── config.py                         # Nạp cấu hình kết nối & hằng số MQTT
│   ├── fan_controller.py                 # Logic điều khiển quạt auto/manual + hysteresis
│   ├── mqtt_client.py                    # Triển khai ThingsBoard/CoreIOT Gateway MQTT API
│   └── cli.py                            # Giao diện dòng lệnh tương tác giả lập kịch bản
├── scripts/
│   ├── tbel_heat_index.tbel              # Tính heat_index (°C) theo phương trình Rothfusz
│   ├── tbel_filter_realtime.tbel         # Lọc bản tin đẩy bù có độ trễ > 120000 ms
│   ├── tbel_filter_applied_sync.tbel     # Lọc Client Attributes chứa khóa applied_*
│   ├── tbel_map_applied_to_shared.tbel   # Ánh xạ applied_* sang Shared Attributes
│   └── widget_rpc_snippets.md            # Mẫu payload RPC chuẩn cho Widget (setTarget, setMode)
├── tools/
│   └── validate_exports.py               # Kiểm tra cú pháp 3 file JSON và quét rò rỉ token
└── tests/
    ├── test_fan_controller.py            # Unit test thuật toán quạt, RPC và chống vòng lặp
    └── test_rulechain_logic.py           # Unit test logic TBEL RuleChain (heat_index, lọc ts, sync)
```

---

## 2. Bảng đối chiếu yêu cầu T11 / T12 / T13

| Hạng mục | Phạm vi chức năng | Thành phần chính | Tệp cấu hình / Mã nguồn liên quan |
| :--- | :--- | :--- | :--- |
| **T11** | **Dashboard giám sát & điều khiển** | - Biểu đồ chuỗi thời gian (`temperature`, `humidity`, `fan_duty`, `heat_index`)<br>- Thẻ trạng thái thiết bị (`status`, `node_state`, `applied_*`)<br>- Khu vực Gateway Health (`nodes_online`, `queue_size`, `last_sync_ts`, `uptime_s`)<br>- Widget gửi RPC (`setTarget`, `setMode`)<br>- Widget chỉnh sửa Shared Attributes tách 2 nhóm: điều khiển (`mode`, `ctrl_t_on`, `ctrl_t_max`, `ctrl_hyst`) và ngưỡng cảnh báo (`alarm_temp_high`, `alarm_hum_high`)<br>- Bảng cảnh báo (Alarms Table) | `coreiot/dashboard.json`<br>`coreiot/scripts/widget_rpc_snippets.md` |
| **T12** | **RuleChain xử lý thông minh** | - Tính chỉ số oi bức `heat_index` (°C) tự động cho mọi bản tin telemetry<br>- Phân luồng bản tin đẩy bù (`now - ts > 120000 ms`): luôn lưu vào Timeseries nhưng không đi qua Device Profile để tránh nổ cảnh báo giả<br>- Đồng bộ ngược cấu hình cục bộ: khi nhận Client Attribute `applied_*`, tự động cắt tiền tố và cập nhật sang Shared Attributes<br>- Tự động tạo/xóa cảnh báo `Node Offline` dựa trên Client Attribute `status` | `coreiot/rulechain.json`<br>`coreiot/scripts/tbel_heat_index.tbel`<br>`coreiot/scripts/tbel_filter_realtime.tbel`<br>`coreiot/scripts/tbel_filter_applied_sync.tbel`<br>`coreiot/scripts/tbel_map_applied_to_shared.tbel` |
| **T13** | **Device Profile, Alarm Rules & Thông báo** | - Device Profile `IoT-Sensor-Node` áp dụng cho `node1`<br>- Luật `High Temperature`: kích hoạt khi `temperature > alarm_temp_high` (ngưỡng động từ Shared Attribute), tự động Clear khi về mức an toàn<br>- Luật `High Humidity`: kích hoạt khi `humidity > alarm_hum_high` (ngưỡng động từ Shared Attribute), tự động Clear khi về mức an toàn<br>- Notification Rule gửi thông báo chuông trên giao diện Web khi phát sinh cảnh báo `High Temperature`, `High Humidity`, `Node Offline` | `coreiot/device_profile.json` |

---

## 3. Tóm tắt giao tiếp MQTT (Gateway API)

Hệ thống kết nối tới broker `app.coreiot.io:1883` (MQTT không TLS) bằng Access Token của Gateway device `iot-gateway` (đã bật cờ **Is gateway**), quản lý thiết bị con `node1`:

| Chức năng | Topic MQTT | Hướng | Ghi chú payload |
| :--- | :--- | :--- | :--- |
| Heartbeat Gateway (10s) | `v1/devices/me/telemetry` | Gateway → CoreIOT | `{"nodes_online", "queue_size", "last_sync_ts", "uptime_s"}` |
| Kết nối / Ngắt kết nối node | `v1/gateway/connect` / `disconnect` | Gateway → CoreIOT | `{"device": "node1"}` |
| Telemetry cảm biến (2s) | `v1/gateway/telemetry` | Gateway → CoreIOT | `{"node1": [{"ts": <epoch_ms>, "values": {"temperature", "humidity", "fan_duty"}}]}` |
| Client Attributes | `v1/gateway/attributes` | Gateway → CoreIOT | Chỉ gửi khi thay đổi: `status`, `fan_duty`, `node_state`, `applied_*` |
| Shared Attributes | `v1/gateway/attributes` (+ `/request`, `/response`) | Hai chiều | Nhóm điều khiển: `mode`, `ctrl_t_on`, `ctrl_t_max`, `ctrl_hyst`; nhóm cảnh báo: `alarm_temp_high`, `alarm_hum_high` |
| RPC điều khiển | `v1/gateway/rpc` | Hai chiều | Hỗ trợ `setTarget` (`{"target": 1, "value": 0..100}`) và `setMode` (`{"mode": "auto"\|"manual"}`) |

---

## 4. Hướng dẫn cài đặt và chạy Mock Gateway

Mock Gateway cho phép kiểm thử toàn bộ luồng telemetry, RPC, đồng bộ Shared/Client Attributes, đẩy bù dữ liệu và cảnh báo trên CoreIOT mà không cần phần cứng thật.

### 4.1. Yêu cầu và cài đặt

Yêu cầu **Python 3.10+**. Từ thư mục gốc của repository, cài đặt các thư viện cần thiết:

```bash
pip install -r coreiot/mock_gateway/requirements.txt
```

### 4.2. Cấu hình biến môi trường

Sao chép tệp mẫu và điền Access Token của thiết bị `iot-gateway` trên CoreIOT:

```powershell
Copy-Item coreiot\mock_gateway\.env.example coreiot\mock_gateway\.env
```

Mở `coreiot/mock_gateway/.env` và cập nhật `COREIOT_TOKEN`:

```dotenv
COREIOT_HOST=app.coreiot.io
COREIOT_PORT=1883
COREIOT_TOKEN=<ACCESS_TOKEN_CUA_IOT_GATEWAY>
```

> **Lưu ý bảo mật:** Không bao giờ commit tệp `.env` hoặc đưa Access Token vào mã nguồn hay tệp JSON. Tệp `coreiot/.gitignore` đã chặn sẵn `.env`.

### 4.3. Khởi chạy CLI

- **Chế độ kiểm thử cục bộ (`--dry-run`)** — không cần kết nối internet hay token, in toàn bộ payload MQTT ra màn hình:

```bash
python -m coreiot.mock_gateway.cli --dry-run
```

- **Chế độ kết nối thật tới `app.coreiot.io:1883`**:

```bash
python -m coreiot.mock_gateway.cli
```

### 4.4. Các lệnh tương tác trên CLI

| Lệnh | Tác dụng | Kịch bản kiểm thử |
| :--- | :--- | :--- |
| `temp <val>` | Đổi nhiệt độ `node1` tức thời (°C) | Kiểm tra hiển thị Dashboard (T11), tính `fan_duty` tự động và cảnh báo `High Temperature` (T13) |
| `hum <val>` | Đổi độ ẩm `node1` tức thời (%) | Kiểm tra biểu đồ độ ẩm, `heat_index` (T12) và cảnh báo `High Humidity` (T13) |
| `backfill [min] [temp] [hum]` | Gửi gói telemetry có `ts` cũ (mặc định: 5 phút trước, `40.0°C`, `90.0%`) | Kiểm tra bộ lọc đẩy bù (T12): dữ liệu xuất hiện trên biểu đồ nhưng không tạo Alarm |
| `local_cfg <key> <val>` | Giả lập thay đổi cấu hình tại local (`mode`, `ctrl_t_on`, `ctrl_t_max`, `ctrl_hyst`) | Kiểm tra đồng bộ ngược `applied_*` → Shared Attributes (T12) |
| `offline` / `online` | Chuyển trạng thái `node1` sang mất kết nối / kết nối lại | Kiểm tra tự động tạo và xóa cảnh báo `Node Offline` (T12) |
| `failsafe` / `ok` | Chuyển `node_state` sang `failsafe` (`fan_duty=50`) hoặc `ok` | Kiểm tra hiển thị trạng thái an toàn trên Dashboard (T11) |
| `status` | In trạng thái hiện tại của `node1` và bộ đếm gói tin | Theo dõi cấu hình và số lượng bản tin đã gửi/nhận |
| `help` / `quit` | Xem danh sách lệnh / Dừng Mock Gateway | Thoát chương trình an toàn |

---

## 5. Hướng dẫn Import 3 tệp cấu hình JSON lên CoreIOT

Khi triển khai lên một tài khoản CoreIOT mới (`https://app.coreiot.io`), thực hiện theo thứ tự sau để đảm bảo các liên kết giữa RuleChain, Device Profile và Dashboard hoạt động chính xác:

### Bước 1 — Chuẩn bị thiết bị Gateway và Child Device
1. Vào **Entities → Devices → Add new device**, tạo thiết bị tên `iot-gateway` và tick chọn **Is gateway**.
2. Mở chi tiết `iot-gateway` → **Copy access token** → điền vào `.env` của Gateway (hoặc Mock Gateway) rồi khởi chạy để hệ thống tự động tạo thiết bị con `node1`.

### Bước 2 — Import RuleChain (`rulechain.json`)
1. Vào **Rule chains → Add rule chain (+) → Import rule chain**.
2. Chọn tệp `coreiot/rulechain.json` và nhấn **Import**.
3. Mở RuleChain vừa import để kiểm tra các node TBEL (tính `heat_index`, lọc `ts`, đồng bộ `applied_*`, cảnh báo `Node Offline`) và lưu lại.

### Bước 3 — Import Device Profile (`device_profile.json`)
1. Vào **Profiles → Device profiles → Add device profile (+) → Import device profile**.
2. Chọn tệp `coreiot/device_profile.json` và nhấn **Import** (tên profile: `IoT-Sensor-Node`).
3. Mở profile `IoT-Sensor-Node`:
   - Tại tab **Details**, đảm bảo **Default rule chain** trỏ đúng tới RuleChain đã import ở Bước 2.
   - Tại tab **Alarm rules**, kiểm tra lại 2 luật `High Temperature` và `High Humidity`.
4. Vào **Entities → Devices**, gán Device Profile `IoT-Sensor-Node` cho thiết bị `node1`, đồng thời khởi tạo các **Shared attributes** mặc định trên `node1`:
   - Nhóm điều khiển: `mode = "auto"`, `ctrl_t_on = 28.0`, `ctrl_t_max = 34.0`, `ctrl_hyst = 1.0`
   - Nhóm cảnh báo: `alarm_temp_high = 36.0`, `alarm_hum_high = 85.0`
5. *(Tùy chọn)* Vào **Notification center → Rules → Add rule** để bật thông báo Web cho các cảnh báo `High Temperature`, `High Humidity` và `Node Offline`.

### Bước 4 — Import Dashboard (`dashboard.json`)
1. Vào **Dashboards → Add dashboard (+) → Import dashboard**.
2. Chọn tệp `coreiot/dashboard.json` và nhấn **Import**.
3. Mở Dashboard vừa import ở chế độ **Edit mode**, vào **Entity aliases** và cập nhật lại 2 alias:
   - `Node1` → trỏ tới thiết bị `node1` hiện có trên tài khoản.
   - `IoTGateway` → trỏ tới thiết bị `iot-gateway` hiện có trên tài khoản.
4. Nhấn **Save** để hoàn tất.

---

## 6. Kiểm thử & Xác thực trước khi commit

Từ thư mục gốc của repository, chạy các lệnh sau để kiểm tra logic và độ an toàn của cấu hình:

```bash
# 1. Chạy toàn bộ unit test (thuật toán quạt + logic RuleChain)
pytest coreiot/tests/ -v

# 2. Kiểm tra tính hợp lệ của 3 file JSON export và quét rò rỉ Access Token / mật khẩu
python coreiot/tools/validate_exports.py

# Bật chế độ --strict khi đã export đủ 3 file JSON để kiểm tra trước lúc nộp bài
python coreiot/tools/validate_exports.py --strict
```
