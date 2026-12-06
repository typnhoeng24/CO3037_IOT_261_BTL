# Đặc tả Thiết kế & Hợp đồng MQTT (`mqtt_contract.md`)

**Đề tài:** Hệ thống giám sát nhiệt ẩm và tự động điều khiển  
**Phạm vi:** ESP Sensor (`src/`) ↔ ESP#2 Hub (`ESP#2/`) ↔ IoT Gateway (`gateway/`) ↔ ThingsBoard Local (`N07`) & CoreIOT (`T15`)

---

## 1. Kiến trúc MQTT 2 tầng

```text
[ESP Sensor] ──(ESP-NOW)──▶ [ESP#2 Hub]
                                │  Tầng 1: MQTT Local (Mosquitto :1883, LAN)
                                ▼
                         [IoT Gateway]
                         ├─ SQLite WAL (store-and-forward, sync_cursor)
                         ├─ Control Engine (hysteresis) & Dispatcher (ACK/retry)
                         └─ Web Local (FastAPI + WebSocket :8000)
                                │  Tầng 2: Gateway MQTT API (2 kết nối độc lập)
                       ┌────────┴────────┐
                       ▼                 ▼
            [ThingsBoard Local]      [CoreIOT]
             (Private Cloud)      (Public Cloud)
```

**Nguyên tắc thiết kế:**
1. **Điều khiển local không phụ thuộc Internet:** Mọi luật tự động (`control_engine`), gửi lệnh (`dispatcher`) và giao diện Web Local hoạt động hoàn toàn trên Tầng 1.
2. **Store-and-forward qua SQLite:** Mọi dữ liệu cảm biến lưu SQLite trước rồi đẩy lên từng cloud qua con trỏ `sync_cursor` độc lập; một cloud gặp sự cố không làm chậm local hay ảnh hưởng cloud còn lại.
3. **Đóng gói xác thực:** ESP chỉ nối Mosquitto nội bộ trong LAN; chỉ Gateway nắm Access Token kết nối lên Cloud.

---

## 2. Tầng 1 — MQTT Local (`ESP#2 Hub` ↔ `Mosquitto` ↔ `Gateway`)

### 2.1 Tham số kết nối Broker
- **Broker:** Eclipse Mosquitto 2.x trên máy/LXC Gateway (`listener 1883`, `persistence true`).
- **Xác thực:** `allow_anonymous false`, xác thực `username` / `password` (`mosquitto_passwd`).
- **Keepalive:** `30` giây.
- **Last Will & Testament (LWT) của ESP#2 Hub:**
  - Topic: `site/hub/status`
  - Payload: `offline`
  - QoS: `1`, Retain: `true`

### 2.2 Bảng Topic Tầng 1

Quy ước đặt tên phân cấp: `site/<entity>/<type>` (`<node_id>` dạng `node1`, `node2`, ...).

| Topic | Chiều | QoS | Retain | Mô tả |
|---|---|---|---|---|
| `site/<node_id>/telemetry` | Hub → GW | 1 | `false` | Dữ liệu nhiệt độ, độ ẩm định kỳ (chu kỳ 5 giây). |
| `site/<node_id>/cmd` | GW → Hub | 1 | **`false`** | Lệnh điều khiển thiết bị chấp hành. **Không dùng Retain** để tránh node nhận lại lệnh cũ sau khi reboot. |
| `site/<node_id>/ack` | Hub → GW | 1 | `false` | Phản hồi kết quả thực thi lệnh khớp theo `cmd_id`. |
| `site/<node_id>/status` | Hub → GW | 1 | **`true`** | Trạng thái từng sensor node (`online` / `offline`). |
| `site/hub/status` | Hub → GW | 1 | **`true`** | Trạng thái kết nối của ESP#2 Hub (`online` khi kết nối, LWT `offline` khi đứt kết nối). |

Gateway subscribe 4 topic: `site/+/telemetry`, `site/+/ack`, `site/+/status`, `site/hub/status`.  
ESP#2 Hub subscribe: `site/+/cmd`.

### 2.3 Định dạng Payload Tầng 1

#### a) Telemetry (`site/<node_id>/telemetry`)
```json
{
  "seq": 12,
  "temperature": 29.4,
  "humidity": 71.2
}
```
- `seq` (unsigned int): Số thứ tự gói tăng dần trên từng node (`1, 2, 3, ...`), dùng để phát hiện mất gói (`seq > last + 1`), bỏ gói trùng (`seq == last`) và nhận biết node khởi động lại (`seq < last`).
- `temperature` (float): Nhiệt độ (°C), miền hợp lệ **`[-40.0, 125.0]`**.
- `humidity` (float): Độ ẩm tương đối (%), miền hợp lệ **`[0.0, 100.0]`**.
- **Timestamp (`ts`):** Không gửi từ ESP; Gateway tự gắn `ts` (mili-giây UTC, đồng bộ NTP) ngay khi nhận để tránh lệch đồng hồ. Gói sai JSON hoặc ngoài miền hợp lệ sẽ bị ghi log cảnh báo và loại bỏ.

#### b) Lệnh điều khiển (`site/<node_id>/cmd`)
```json
{
  "cmd_id": 5,
  "target": 1,
  "value": 1
}
```
- `cmd_id` (int): ID lệnh tăng dần do Gateway cấp (lưu bền trong SQLite `MAX(cmd_id) + 1`, không bị trùng sau khi khởi động lại). Khi thử lại do timeout, Gateway gửi lại **cùng `cmd_id`** để đảm bảo idempotent.
- `target` (int): Mã thiết bị chấp hành (xem mục 2.4).
- `value` (int): `1` = Bật (ON), `0` = Tắt (OFF).

#### c) Phản hồi lệnh (`site/<node_id>/ack`)
```json
{
  "cmd_id": 5,
  "target": 1,
  "value": 1,
  "status": 0
}
```

#### d) Trạng thái (`site/<node_id>/status` và `site/hub/status`)
- Chuỗi thuần `"online"` hoặc `"offline"` (Gateway cũng hỗ trợ dạng JSON `{"status":"online"}`).
- Khi `site/hub/status` nhận `"offline"` (từ LWT), Gateway lập tức đánh dấu toàn bộ node là offline.
- Watchdog phía Gateway: nếu node không gửi gói mới quá `offline_after_s` (mặc định `15s` = 3 × chu kỳ 5s) thì tự đánh dấu offline.

### 2.4 Bảng ánh xạ thiết bị chấp hành (`target`)

| `target` | Tên key mặc định | Thiết bị / Chức năng | Luật tự động (`AUTO`) |
|---|---|---|---|
| `1` | `target_1` | Làm mát / Quạt (`cooling`, hiện test trên LED GPIO 48 của ESP#2) | `direction: above` — Bật khi `temperature > temp_high`, tắt khi `temperature < temp_low`. |
| `2` | `target_2` | Tạo ẩm / Phun sương (`humidifier`) | `direction: below` — Bật khi `humidity < hum_low`, tắt khi `humidity > hum_high`. |

### 2.5 Bảng mã trạng thái lệnh (`status`)

| Mã | Hằng số | Nguồn | Ý nghĩa |
|---|---|---|---|
| `0` | `STATUS_OK` | Node | Thực thi thành công. |
| `1` | `STATUS_BUSY` | Node | Thiết bị đang bận, không thể thực thi lúc này. |
| `2` | `STATUS_TARGET_INVALID` | Node | Mã `target` không tồn tại trên node. |
| `3` | `STATUS_FAILED` | Node | Lỗi phần cứng khi thực thi. |
| `10` | `STATUS_REJECTED` | Gateway | Từ chối lệnh `auto` vì node đang ở chế độ `manual`. |
| `11` | `STATUS_TIMEOUT` | Gateway | Không nhận được ACK sau `1 + max_retries` lần gửi (mặc định timeout `1.0s`, tối đa `3` lần thử lại). |

---

## 3. Tầng 2 — MQTT Cloud (`Gateway` ↔ `ThingsBoard Local` & `CoreIOT`)

Cả hai nền tảng dùng chung chuẩn **ThingsBoard Gateway MQTT API** (device trên Cloud bắt buộc bật cờ **Is gateway**).

### 3.1 Tham số kết nối Cloud
- **Client ID:** `gw-<cloud_name>` (ví dụ `gw-tb_local`, `gw-coreiot`).
- **Xác thực:** `username = <ACCESS_TOKEN>`, `password` để trống (không in token ra log).
- **Cổng & TLS:** `1883` (không TLS) hoặc `8883` (TLS).
- **Reconnect:** Tự động reconnect với backoff `1s → 60s`. Trong `_on_connect`, Gateway luôn subscribe lại 3 topic chiều xuống, khai báo lại toàn bộ `known_nodes` qua `v1/gateway/connect`, và (nếu `sync_config: true`) gửi `v1/gateway/attributes/request` để kéo lại cấu hình mới nhất.

### 3.2 Bảng Topic Tầng 2

| Chức năng | Topic | Chiều | QoS | Payload |
|---|---|---|---|---|
| Khai báo node online | `v1/gateway/connect` | GW → Cloud | 1 | `{"device":"node1"}` |
| Báo node offline | `v1/gateway/disconnect` | GW → Cloud | 1 | `{"device":"node1"}` |
| Đẩy telemetry theo lô | `v1/gateway/telemetry` | GW → Cloud | 1 | `{"node1":[{"ts":1764576000000,"values":{"temperature":29.4,"humidity":71.2}}]}` |
| Heartbeat của Gateway | `v1/devices/me/telemetry` | GW → Cloud | 1 | `{"nodes_online":1,"uptime_s":3600,"queue_size":0,"last_sync_ts":1764576005000}` |
| Gửi Client Attributes | `v1/gateway/attributes` | GW → Cloud | 1 | `{"node1":{"target_1":1,"applied_temp_high":32.0,"applied_mode":"auto"}}` |
| Nhận RPC | `v1/gateway/rpc` | Cloud → GW | 1 | `{"device":"node1","data":{"id":7,"method":"setTarget","params":{"target":1,"value":1}}}` |
| Trả lời RPC | `v1/gateway/rpc` | GW → Cloud | 1 | `{"device":"node1","id":7,"data":{"success":true,"status":0}}` |
| Nhận Shared Attributes | `v1/gateway/attributes` | Cloud → GW | 1 | `{"device":"node1","data":{"temp_high":33.0,"mode":"auto"}}` |
| Yêu cầu Shared Attributes | `v1/gateway/attributes/request` | GW → Cloud | 1 | `{"id":1,"device":"node1","client":false,"keys":["mode","temp_high","temp_low","hum_high","hum_low"]}` |
| Phản hồi Shared Attributes | `v1/gateway/attributes/response` | Cloud → GW | 1 | `{"id":1,"device":"node1","values":{"temp_high":33.0,"mode":"auto"}}` |

### 3.3 Đặc tả RPC (hỗ trợ trên cả 2 Cloud)

| Method | Params | Hành vi của Gateway | Phản hồi `data` |
|---|---|---|---|
| `setTarget` | `{"target": 1, "value": 1}` | Tạo `Command(source="cloud:<name>")` đưa qua `dispatcher` gửi xuống ESP#2 và chờ ACK. | `{"success": true, "status": 0}` |
| `setMode` | `{"mode": "auto" \| "manual"}` | Lưu `<node_id>:mode` vào SQLite, báo ngược Client Attribute `applied_mode`. | `{"success": true, "mode": "auto"}` |

### 3.4 Đặc tả Attributes (tránh xung đột cấu hình)

- **Shared Attributes (1 chiều từ Cloud có `sync_config: true` — mặc định `coreiot`):**
  - Danh sách khóa hợp lệ:
    - `mode`: `"auto"` hoặc `"manual"`
    - `temp_high`, `temp_low`: float trong `[-40.0, 125.0]`
    - `hum_high`, `hum_low`: float trong `[0.0, 100.0]`
  - Giá trị hợp lệ được lưu vào bảng `config` theo khóa `<node_id>:<key>` và Gateway gửi xác nhận ngược lại bằng **Client Attributes** với tiền tố `applied_` (`applied_mode`, `applied_temp_high`, `applied_temp_low`, `applied_hum_high`, `applied_hum_low`).
- **Client Attributes đồng bộ trạng thái thiết bị (gửi lên cả 2 Cloud sau mỗi ACK `STATUS_OK`):**
  - Gửi `{"<node_id>": {"target_1": 1}}` (kiểu số nguyên `1` = ON, `0` = OFF).
  - Trên Dashboard của ThingsBoard Local & CoreIOT, widget Switch đọc trạng thái từ **Client attributes**, key `target_1`, với điều kiện `'On' when result is` = **Integer `1`** để đồng bộ trạng thái 3 chiều (`Web Local` ↔ `ThingsBoard Local` ↔ `CoreIOT`).

---

## 4. Cơ chế tin cậy & đẩy bù (Store-and-Forward)

1. **Đảm bảo không mất dữ liệu telemetry:**
   - Khi nhận telemetry từ `site/+/telemetry`, Gateway lưu vào bảng `telemetry` trong SQLite (chế độ `WAL`) trước khi đồng bộ.
   - Mỗi cloud chạy một `sync_loop` riêng: đọc tối đa `batch_size` (mặc định `200`) bản ghi có `id > sync_cursor.last_id`, gửi lên `v1/gateway/telemetry` với QoS 1 và **chỉ cập nhật `sync_cursor.last_id` sau khi broker trả `PUBACK`**.
   - Khi đẩy bù sau mất mạng, dữ liệu giữ nguyên `ts` gốc; nếu một lô bị gửi lại do rớt mạng giữa chừng, ThingsBoard tự ghi đè theo `(device, key, ts)` nên không gây trùng lặp đồ thị.
2. **Đảm bảo tin cậy lệnh điều khiển:**
   - Mọi lệnh (từ `auto`, `manual` Web Local, hay `cloud:*` RPC) đều đi qua một điểm duy nhất là `dispatcher`.
   - `dispatcher` chờ ACK trong `ack_timeout_s` (`1.0s`), thử lại tối đa `max_retries` (`3` lần) với cùng `cmd_id`, và ghi log đầy đủ (`created_at`, `acked_at`, `retries`, `status`) vào bảng `commands` để đo độ trễ điều khiển.
3. **Chống bật/tắt liên tục (Hysteresis + Min Switch Interval):**
   - `control_engine` giữ nguyên trạng thái khi giá trị nằm trong vùng chết `[off_t, on_t]` và chỉ cho phép đổi trạng thái mới sau tối thiểu `min_switch_interval_s` (`30s`).
