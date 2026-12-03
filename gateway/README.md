# IoT Gateway (ThingsBoard Local + CoreIOT)

Phạm vi: **T08** (gateway local), **T15** (đồng bộ CoreIOT), **N07** (ThingsBoard tự host). Web local (T10) đang tạm hoãn.

## 1. Cài đặt

```powershell
cd gateway
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item config.example.yaml config.yaml
```

Mở `gateway/config.yaml` (file này đã nằm trong `.gitignore`, **không commit**) và điền các giá trị `CHANGE_ME`.

## 2. Chạy Gateway & Web Local

```powershell
cd gateway
python -m app.main
# Hoặc chỉ định file config / log level / tắt web local:
python -m app.main --config config.yaml --log-level DEBUG
python -m app.main --no-web
```

Mở trình duyệt tại **`http://127.0.0.1:8000`** để:
- Xem trạng thái kết nối & chỉnh sửa Mosquitto / ThingsBoard local / CoreIOT (lưu vào `config.yaml` và tự kết nối lại).
- Thêm/xóa node, theo dõi nhiệt độ/độ ẩm realtime qua WebSocket.
- Chuyển chế độ `AUTO / MANUAL`, bật/tắt thiết bị (có phản hồi ACK + độ trễ ms), chỉnh ngưỡng điều khiển và xem lịch sử lệnh.

## 3. Chạy Node giả lập (`fake_node.py`)

```powershell
cd gateway
python tools/fake_node.py --host 127.0.0.1 --port 1883 --username gateway --password <MAT_KHAU> --nodes node1 --interval 5
```

Một số tùy chọn hữu ích khi kiểm thử:
- `--temp 34.0`: nhiệt độ vượt ngưỡng bật `cooling`.
- `--drop-every 5`: cố ý bỏ 1 gói mỗi 5 gói để kiểm tra phát hiện mất gói `seq`.
- `--reset-seq-after 10`: giả lập node khởi động lại.
- `--drop-ack`: không trả ACK để kiểm tra retry và timeout của `dispatcher`.

## 4. Chạy Unit Test

```powershell
cd gateway
python -m pytest -v
```

## 5. Kiểm tra hàng đợi đồng bộ trong SQLite

```sql
SELECT c.target, (SELECT MAX(id) FROM telemetry) - c.last_id AS dang_cho
FROM sync_cursor c;
```
