# Cấu hình Payload RPC cho Widget Dashboard CoreIOT (T11)

Tài liệu này cung cấp cấu hình chuẩn cho các Widget điều khiển trên Dashboard `app.coreiot.io` gửi lệnh RPC xuống thiết bị con `node1` (thông qua Gateway `iot-gateway` trên topic `v1/gateway/rpc`).

---

## 1. Quy ước giao tiếp RPC chuẩn

- **Target Entity:** Entity Alias `Node1` (Device `node1`).
- **RPC Type:** Two-way RPC (khuyến nghị timeout `5000 ms`) hoặc One-way RPC.
- **Hai method được Gateway hỗ trợ:**
  1. `setTarget` — Điều chỉnh tốc độ quạt (`0..100`, bước `5%`). Nếu thiết bị đang ở chế độ `auto`, Gateway sẽ tự động chuyển sang `manual` và áp dụng ngay mức quạt mới.
  2. `setMode` — Chuyển đổi chế độ điều khiển (`"auto"` hoặc `"manual"`). Nếu chuyển về `"auto"`, Gateway tính lại `fan_duty` ngay từ nhiệt độ gần nhất.

### Định dạng JSON Response từ Gateway (`v1/gateway/rpc`)

```json
{
  "success": true,
  "result": "applied",
  "applied_value": 80,
  "state": "ok",
  "mode": "manual"
}
```

---

## 2. Widget điều khiển tốc độ quạt (`setTarget`)

### 2.1. Widget Slider / Knob Control (Khuyến nghị: `Knob control` hoặc `Slider` trong nhóm *Control widgets*)

- **Target device:** `Node1`
- **Min value:** `0` | **Max value:** `100` | **Step:** `5`
- **Initial state (đọc giá trị hiện tại):**
  - Type: `Get attribute`
  - Attribute scope: `Client attributes`
  - Attribute key: `fan_duty`
- **Action khi người dùng kéo thanh trượt (Set value):**
  - Action type: `Execute RPC`
  - Method name: `setTarget`
  - Request timeout: `5000` (ms)
  - **Value / Params (JSON hoặc JS converter function tùy phiên bản widget):**

Nếu widget cho phép nhập **Params JSON template** với biến `value`:

```json
{
  "target": 1,
  "value": ${value}
}
```

Nếu widget dùng **Convert value function (JavaScript)** (CoreIOT / ThingsBoard v4.x Knob & Slider):

```javascript
// Tham số đầu vào là `value` (số từ 0 đến 100)
return {
  target: 1,
  value: Math.round(Number(value))
};
```

### 2.2. Các nút bấm nhanh (RPC Button — tùy chọn)

Có thể thêm 3 nút `Command button` (nhóm *Control widgets*) cho các mức thường dùng:

| Nhãn nút | Method | Params (JSON) |
| :--- | :--- | :--- |
| **Tắt quạt (0%)** | `setTarget` | `{"target": 1, "value": 0}` |
| **Quạt 50%** | `setTarget` | `{"target": 1, "value": 50}` |
| **Quạt 100%** | `setTarget` | `{"target": 1, "value": 100}` |

---

## 3. Widget chuyển chế độ Auto / Manual (`setMode`)

### 3.1. Hai nút `Command button` tách biệt (Dễ thao tác nhất, ít lỗi nhất)

- **Target device:** `Node1`
- **Request timeout:** `5000` (ms)

| Nhãn nút | Method | Params (JSON) |
| :--- | :--- | :--- |
| **Chế độ AUTO** | `setMode` | `{"mode": "auto"}` |
| **Chế độ MANUAL** | `setMode` | `{"mode": "manual"}` |

### 3.2. Widget `Switch control` (Tùy chọn: Bật = `auto`, Tắt = `manual`)

- **Target device:** `Node1`
- **Initial state (Get value):**
  - Type: `Get attribute`
  - Attribute scope: `Client attributes` (key `applied_mode`) hoặc `Shared attributes` (key `mode`)
  - **Parse value function (JavaScript):**
    ```javascript
    return data === "auto";
    ```
- **On / Off action (Set value):**
  - **Turn ON (Auto):** Method `setMode`, Params:
    ```json
    {"mode": "auto"}
    ```
  - **Turn OFF (Manual):** Method `setMode`, Params:
    ```json
    {"mode": "manual"}
    ```

---

## 4. Kiểm tra nhanh sau khi bấm Widget

1. Trên cửa sổ terminal chạy Mock Gateway (`python -m coreiot.mock_gateway.cli`), quan sát log nhận RPC và phản hồi `success: true`.
2. Trên Dashboard CoreIOT, kiểm tra các Value Card đọc **Client Attributes** cập nhật tức thì:
   - `fan_duty`: đổi sang giá trị mới.
   - `applied_mode`: đổi sang `"manual"` (khi gọi `setTarget`) hoặc `"auto"`/`"manual"` (khi gọi `setMode`).
3. Nhờ luồng đồng bộ ngược ở RuleChain T12 (`tbel_filter_applied_sync.tbel` -> `tbel_map_applied_to_shared.tbel`), Shared Attribute `mode` cũng sẽ tự đồng bộ khớp với `applied_mode`.
