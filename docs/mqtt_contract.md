# MQTT contract — Firmware (B) ↔ Gateway (A)

Phiên bản: 0.3 (07/12/2026) · Nguồn quyết định: `team_agreements_071226_v2`, mục 1.
File này và `team_agreements` trao đổi qua kênh riêng của nhóm, không đưa lên GitHub. Mọi thay đổi: sửa file này trước, A và B cùng xác nhận rồi mới sửa code.

> **Chưa chốt:** cơ chế dò kênh WiFi (mục 1.10). (Mục 1.2 đã chốt theo bảng topic & payload bên dưới.)
> **Tạm hoãn, đang cân nhắc:** trạng thái `sensor_err` (các chỗ đánh dấu *[hoãn]*).
> **Thay đổi so với v0.2:** retry theo đề xuất của A (mục 6); bỏ chống trùng `cmd_id` ở hub và node; bỏ `result = "stale"`; ACK thêm `target`; node khởi động ở failsafe; mọi khóa dùng snake_case (`readingId` → `reading_id`).

## 1. Thành phần

| Thành phần | Vai trò |
|---|---|
| ESP cảm biến (`node1`, Slave) | Đọc SHT40 qua Modbus RS485 mỗi 2 s, điều khiển quạt PWM. Không giữ logic điều khiển |
| ESP#2 (hub, Master) | Cầu nối ESP-NOW ↔ MQTT, chuyển gói nhị phân sang JSON và ngược lại. **Không giữ trạng thái lệnh:** không lọc trùng, không tự thử lại |
| Gateway (PC) | Mosquitto + logic điều khiển + cầu nối CoreIOT. Gắn `ts`, cấp `cmd_id`, quản lý hàng đợi lệnh và retry |

## 2. Broker

- Mosquitto trên máy gateway, cổng 1883, IP cố định (mục 3.2).
- Hai user: `gateway`, `hub`. Mật khẩu nằm trong `secrets.h` / `gateway/config.yaml`, không commit (mục 3.3, 3.4).
- Payload là JSON UTF-8. Mọi khóa dùng snake_case.

## 3. Topic

| Topic | Chiều | QoS | Retain | Nội dung |
|---|---|---|---|---|
| `site/<node_id>/telemetry` | hub → gateway | 0 | không | Số đo + trạng thái quạt, mỗi 2 s |
| `site/<node_id>/cmd` | gateway → hub | 1 | không | Lệnh điều khiển |
| `site/<node_id>/ack` | hub → gateway | 1 | không | Kết quả thực thi lệnh |
| `site/<node_id>/status` | hub → gateway | 1 | **có** | `online` / `offline` của node |
| `site/hub/status` | hub → gateway | 1 | **có** | `online` / `offline` của hub (LWT) |

`node_id = node<id>`, `id` là số nguyên từ 1 (mục 1.3). Hiện chỉ có `node1`.

## 4. Payload

### 4.1 Telemetry

```json
{"reading_id": 1042, "temperature": 29.4, "humidity": 71.2, "applied_value": 50, "state": "ok"}
```

| Khóa | Kiểu | Ý nghĩa |
|---|---|---|
| `reading_id` | uint32 | Số thứ tự lần đọc, tăng dần; về 0 khi node khởi động lại |
| `temperature` | float, °C, 1 chữ số thập phân | Hợp lệ `[-40, 60]` (mục 1.11) |
| `humidity` | float, %RH, 1 chữ số thập phân | Hợp lệ `[0, 100]` (mục 1.11) |
| `applied_value` | uint8, % (0–100) | Mức quạt **đang thực sự chạy** (mục 5) |
| `state` | string | Trạng thái điều khiển của node (mục 5) |

- Hub bỏ gói có nhiệt độ hoặc độ ẩm ngoài khoảng hợp lệ, không publish. Gateway kiểm tra lại lần nữa.
- *[hoãn]* Khi Modbus timeout, node vẫn gửi telemetry với `state = "sensor_err"`, `temperature` và `humidity` là `null`.
- **Không có `ts` trong payload.** Gateway gắn `ts` = epoch ms lúc nhận (mục 1.12); web local và dashboard hiển thị theo UTC+7.

### 4.2 Lệnh

```json
{"cmd_id": 1733540012, "target": 1, "value": 80, "ttl_s": 6}
```

| Khóa | Kiểu | Ý nghĩa |
|---|---|---|
| `cmd_id` | uint32 | Do gateway cấp, mỗi lệnh mới một giá trị (mục 6) |
| `target` | uint8 | Bảng `target` (mục 1.4): `1` = quạt mini PWM trên `node1` |
| `value` | uint8, % (0–100) | Mức quạt yêu cầu, **giá trị tuyệt đối**. Node quy đổi sang duty 0–255 |
| `ttl_s` | uint8, giây | Thời hạn lease; hiện cố định `6` (= 3 × chu kỳ 2 s, mục 1.6b) |

### 4.3 ACK

```json
{"cmd_id": 1733540012, "target": 1, "result": "applied", "applied_value": 80, "state": "ok"}
```

| Khóa | Kiểu | Ý nghĩa |
|---|---|---|
| `cmd_id` | uint32 | Lệnh được trả lời |
| `target` | uint8 | Thiết bị được điều khiển, giúp gateway xử lý ACK độc lập và dễ mở rộng thêm actuator |
| `result` | string | `applied`: đã thực thi · `invalid`: `target` hoặc `value` sai, không thực thi |
| `applied_value` | uint8, % | Mức quạt sau khi xử lý lệnh này |
| `state` | string | Như telemetry |

`result` dùng cho giao diện T10: hiển thị "đã áp dụng" hoặc "lệnh lỗi"; gateway tự hiển thị "hết thời gian" khi không có ACK.

### 4.4 Status

```
site/node1/status  →  online | offline
site/hub/status    →  online | offline
```

Chuỗi trần, không JSON. Retain để gateway khởi động lại vẫn biết trạng thái hiện tại.

## 5. `applied_value` và `state`

**`applied_value`** là mức quạt node đang thực sự chạy, đơn vị %, không phải duty thô 0–255. Khi node ở failsafe thì là `50` (`FAILSAFE_DUTY`, mục 1.6b).

**`state`** là trạng thái điều khiển do **node tự báo**:

| Giá trị | Nghĩa |
|---|---|
| `ok` | Đang chạy theo lệnh gateway, lease còn hạn |
| `failsafe` | Chưa có lệnh nào kể từ khi khởi động, hoặc quá `ttl_s` không nhận lệnh mới. Quạt chạy `FAILSAFE_DUTY` |
| `sensor_err` *[hoãn]* | Đọc Modbus thất bại; quạt vẫn theo lease bình thường |

**Khởi động:** node bắt đầu ở `state = "failsafe"`, `applied_value = 50`, chuyển sang `ok` khi nhận lệnh hợp lệ đầu tiên.

Online/offline không thuộc `state`: node offline thì không gửi được gì, nên hub suy ra và publish ở topic `status` (mục 1.7).

## 6. Quy tắc

**Chu kỳ**
- Node đọc cảm biến và gửi telemetry mỗi 2 s; chu kỳ cố định trên node, không đổi từ xa (mục 1.13).

**Lệnh là giá trị tuyệt đối, nên áp dụng lại không sao**
- Áp dụng "quạt 80%" hai lần cho cùng kết quả như một lần. Vì vậy **hub và node không lọc trùng `cmd_id`**: node thực thi mọi CMD hợp lệ nhận được và gửi ACK cho từng CMD.
- Việc tránh chồng chéo nằm hoàn toàn ở gateway (bên dưới). Nếu sau này thêm lệnh không tuyệt đối (ví dụ "tăng 10%"), phải xem lại mục này.

**Hàng đợi lệnh ở gateway (mỗi node)**
- Tối đa **1 lệnh đang chờ ACK** (in-flight) mỗi node: hàng đợi một phần tử, lệnh mới thay lệnh cũ. Có lệnh mới thì **hủy retry của lệnh cũ**.
- ACK có `cmd_id` khác lệnh đang chờ (ACK đến muộn của lệnh đã bị thay) thì gateway bỏ qua, chỉ ghi log.
- Lệnh RPC trùng từ CoreIOT (ví dụ bấm hai lần) đi qua cùng hàng đợi này: lệnh sau thay lệnh trước.

**Retry**

| Loại lệnh | Timeout chờ ACK | Retry | Ghi chú |
|---|---|---|---|
| Đổi giá trị (auto đổi mức, RPC, manual) | 0.5 s | tối đa 2 lần, cùng `cmd_id` | Xong trong 1.5 s, trước chu kỳ 2 s kế tiếp |
| Gia hạn lease (giá trị không đổi) | không chờ | không retry | Lần gia hạn 2 s sau thay cho retry; lease 6 s chịu được mất 2 lần liên tiếp |

- Gateway gửi lệnh cho `node1` **mỗi chu kỳ 2 s** để gia hạn lease, mỗi lần một `cmd_id` mới. Nếu đang có lệnh đổi giá trị chờ ACK thì bỏ qua lần gia hạn đó, vì chính lệnh đó đã gia hạn lease.
- **Dừng gửi lệnh gia hạn khi `site/node1/status = offline`**; gửi lại ngay khi node `online`.
- Hết retry mà không có ACK: gateway báo lệnh thất bại (T10, và trả lỗi cho RPC CoreIOT).

**`cmd_id`**
- uint32, gateway tăng 1 mỗi lệnh mới, khởi tạo bằng epoch giây lúc gateway khởi động.
- Vì hub và node không còn so sánh `cmd_id`, giá trị chỉ cần **khác** các lệnh gần đây để gateway ghép ACK đúng lệnh. Không cần lưu `cmd_id` lớn nhất vào DB.

**ACK phía node (mục 1.8)**
- Node gửi ACK ngay sau khi xử lý, trước telemetry đang chờ (task CMD có ưu tiên FreeRTOS cao hơn task telemetry, hai task ghim cùng core). Hub publish ACK ngay khi nhận.

**Offline (mục 1.7)**
- Hub publish `site/node1/status = offline` khi không nhận gói nào từ node trong 6 s (3 × chu kỳ), `online` khi có gói lại.
- Hub đặt LWT `site/hub/status = offline` (retain, QoS 1) khi kết nối broker; publish `online` (retain) ngay sau khi kết nối.

## 7. Ánh xạ ESP-NOW ↔ MQTT

Gói ESP-NOW là struct `packed` dùng chung trong `espnow_protocol.h` (mục 1.1). Hub chuyển sang JSON: bỏ `type` (topic đã nói rõ loại gói), đổi `id` thành `node_id` trong topic.

```c
#pragma once
#include <stdint.h>

enum : uint8_t { MSG_TELEMETRY = 1, MSG_CMD = 2, MSG_ACK = 3 };
enum : uint8_t { ST_OK = 0, ST_FAILSAFE = 1, ST_SENSOR_ERR = 2 /* [hoãn] */ };
enum : uint8_t { RES_APPLIED = 0, RES_INVALID = 1 };

typedef struct __attribute__((packed)) {
  uint8_t  type;           // MSG_TELEMETRY
  uint8_t  id;             // node id → topic site/node<id>/...
  uint32_t reading_id;
  float    temp;           // [hoãn] NAN khi sensor_err → JSON null
  float    hum;
  uint8_t  applied_value;  // %
  uint8_t  state;          // ST_*
} telemetry_pkt_t;

typedef struct __attribute__((packed)) {
  uint8_t  type;           // MSG_CMD
  uint8_t  id;             // node đích
  uint32_t cmd_id;
  uint8_t  target;
  uint8_t  value;          // %, giá trị tuyệt đối
  uint8_t  ttl_s;
} cmd_pkt_t;

typedef struct __attribute__((packed)) {
  uint8_t  type;           // MSG_ACK
  uint8_t  id;
  uint32_t cmd_id;
  uint8_t  target;
  uint8_t  result;         // RES_*
  uint8_t  applied_value;  // %
  uint8_t  state;          // ST_*
} ack_pkt_t;
```

| ESP-NOW | JSON |
|---|---|
| `temp`, `hum` | `temperature`, `humidity` (làm tròn 1 chữ số; *[hoãn]* NAN → `null`) |
| `state` `0/1/2` | `"ok"` / `"failsafe"` / `"sensor_err"` *[hoãn]* |
| `result` `0/1` | `"applied"` / `"invalid"` |

## 8. Ví dụ

**Đổi giá trị, ACK về ngay**
```
t=0.000  gateway → site/node1/cmd        {"cmd_id":1733540012,"target":1,"value":80,"ttl_s":6}
t=0.015  node1   áp dụng 80%, gửi ACK ngay
t=0.030  hub     → site/node1/ack        {"cmd_id":1733540012,"target":1,"result":"applied","applied_value":80,"state":"ok"}
t=1.200  hub     → site/node1/telemetry  {"reading_id":1043,"temperature":29.6,"humidity":70.9,"applied_value":80,"state":"ok"}
t=2.000  gateway → site/node1/cmd        {"cmd_id":1733540013,"target":1,"value":80,"ttl_s":6}   (gia hạn, không chờ ACK)
```

**Đổi giá trị, ACK đầu bị mất**
```
t=0.000  gateway → cmd 1733540020 (value 30)      node áp dụng 30%, ACK bị mất
t=0.500  gateway → retry cmd 1733540020           node áp dụng lại 30% (không đổi gì), ACK về
t=0.520  gateway nhận ACK 1733540020 → báo "đã áp dụng"
```
