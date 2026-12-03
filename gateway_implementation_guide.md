# Hướng dẫn hiện thực IoT Gateway: ThingsBoard local và đồng bộ CoreIOT

Phạm vi: **T08** (gateway local), **T15** (đồng bộ với CoreIOT), **N07** (ThingsBoard tự host). Web local (T10) tạm hoãn nên không có `api.py` và `web/`. Tài liệu bám theo `docs/mqtt_contract.md`; nếu có khác biệt thì contract thắng.

## 0. Quyết định thiết kế quan trọng

1. **Mọi dữ liệu đi qua SQLite trước, rồi một vòng lặp đồng bộ đẩy lên từng cloud.** Không có đường "trực tiếp" và đường "đẩy bù" riêng. Khi cloud sống, độ trễ chỉ khoảng 1 giây; khi cloud chết, dữ liệu nằm lại trong DB và được đẩy tiếp khi có mạng. Một đường duy nhất nên ít lỗi hơn.
2. **Mỗi cloud có con trỏ riêng** (`sync_cursor`): CoreIOT và ThingsBoard local đẩy độc lập, cái nào sập không kéo cái kia.
3. **Cloud chết không được làm chậm điều khiển local.** Control engine, dispatcher và MQTT local không phụ thuộc cloud. Mỗi cloud chạy trong thread MQTT riêng và task đồng bộ riêng.
4. **Cấu hình (ngưỡng, chế độ) đồng bộ một chiều từ CoreIOT xuống gateway**, gateway báo lại giá trị đã áp dụng bằng client attributes. Lý do: thiết bị chỉ ghi được client attributes qua MQTT, còn shared attributes do server, giao diện hoặc REST ghi. ThingsBoard local chỉ nhận dữ liệu và RPC, không đồng bộ cấu hình, để tránh hai nguồn xung đột.
5. **Lệnh từ cloud vẫn đi qua `dispatcher`**, như lệnh tự động.

## 1. Chuẩn bị hai cloud

### 1.1 ThingsBoard local

1. Đăng nhập giao diện ThingsBoard local.
2. Devices → thêm device, **bật "Is gateway"**, đặt tên ví dụ `gateway-local`.
3. Copy **access token** của device này vào `config.yaml` (không commit).
4. Ghi lại cổng MQTT của ThingsBoard (khác 1883, vì Mosquitto đã dùng cổng 1883).

Kiểm tra kết nối bằng `mosquitto_pub` trước khi viết code:

```bash
# khai báo node con
mosquitto_pub -h 127.0.0.1 -p <CỔNG_MQTT_TB> -u <TOKEN_GATEWAY> \
  -t v1/gateway/connect -m '{"device":"node1"}'

# đẩy một điểm telemetry (ts là mili-giây epoch)
mosquitto_pub -h 127.0.0.1 -p <CỔNG_MQTT_TB> -u <TOKEN_GATEWAY> \
  -t v1/gateway/telemetry \
  -m '{"node1":[{"ts":1764576000000,"values":{"temperature":29.4,"humidity":71.2}}]}'
```

Trên giao diện, thiết bị `node1` phải xuất hiện và có Latest telemetry. Nếu chưa thấy, đừng viết tiếp, kiểm tra token, cổng và log của ThingsBoard.

### 1.2 CoreIOT

Tạo device gateway tương tự (bật *Is gateway*), lấy token. Địa chỉ server, cổng và có dùng TLS hay không phụ thuộc instance của trường, bạn xem lại cách đã kết nối ở **LAB1** (thông báo ghi T08 và T15 "giống LAB1"). Nếu CoreIOT hạn chế Gateway API hoặc giới hạn tốc độ, xem mục 6.

## 2. Cấu hình

`gateway/config.example.yaml`:

```yaml
mqtt_local:
  host: 127.0.0.1
  port: 1883
  username: gateway
  password: CHANGE_ME

clouds:
  - name: tb_local
    host: 127.0.0.1
    port: 8883            # cổng MQTT bạn đã ánh xạ cho ThingsBoard, ví dụ
    token: CHANGE_ME
    tls: false
    sync_config: false    # chỉ phản chiếu dữ liệu
  - name: coreiot
    host: CHANGE_ME
    port: 1883
    token: CHANGE_ME
    tls: false
    sync_config: true     # nhận ngưỡng/chế độ từ shared attributes

nodes:
  - node_id: node1
    offline_after_s: 15

defaults:                 # dùng khi cloud chưa gửi giá trị
  mode: auto
  temp_high: 32.0
  temp_low: 30.0
  hum_low: 60
  hum_high: 80

rules:                    # luật điều khiển, đổi thiết bị chỉ cần sửa đây
  - name: cooling
    sensor_node: node1
    sensor: temperature
    direction: above      # bật khi vượt on_key, tắt khi xuống dưới off_key
    on_key: temp_high
    off_key: temp_low
    target_node: node1
    target: 1             # TBD: chốt theo bảng target
  - name: humidifier
    sensor_node: node1
    sensor: humidity
    direction: below      # bật khi thấp hơn on_key, tắt khi vượt off_key
    on_key: hum_low
    off_key: hum_high
    target_node: node1
    target: 2             # TBD

control:
  min_switch_interval_s: 30

dispatcher:
  ack_timeout_s: 1.0
  max_retries: 3

sync:
  batch_size: 200
  idle_sleep_s: 1.0
  heartbeat_s: 10

storage:
  db_path: data/gateway.db
```

Thiết bị chấp hành chưa chốt (mục `target` đang TBD) nên luật nằm trong cấu hình, code không nhắc tên thiết bị nào.

## 3. Các bước hiện thực

### Bước 1: Nền tảng (`models.py`, `bus.py`, `config.py`, `storage.py`)

`models.py`:

```python
from dataclasses import dataclass

STATUS_OK, STATUS_BUSY, STATUS_TARGET_INVALID, STATUS_FAILED = 0, 1, 2, 3
STATUS_REJECTED, STATUS_TIMEOUT = 10, 11     # trạng thái nội bộ của gateway

@dataclass
class Telemetry:
    node_id: str
    ts: int            # mili-giây epoch, gateway gắn khi nhận
    seq: int
    temperature: float
    humidity: float

@dataclass
class Ack:
    node_id: str
    cmd_id: int
    target: int
    value: int
    status: int

@dataclass
class Command:
    node_id: str
    target: int
    value: int
    source: str        # "auto" | "cloud:<tên>" | "manual"
    cmd_id: int = 0
```

`bus.py`:

```python
import asyncio, logging
log = logging.getLogger("bus")

class Bus:
    def __init__(self):
        self._subs: dict[str, list[asyncio.Queue]] = {}

    def subscribe(self, topic: str, maxsize: int = 1000) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize)
        self._subs.setdefault(topic, []).append(q)
        return q

    def publish(self, topic: str, event) -> None:
        for q in self._subs.get(topic, []):
            try:
                q.put_nowait(event)
            except asyncio.QueueFull:
                log.warning("bus %s day, bo su kien", topic)
```

Callback của paho chạy ở thread khác, nên đẩy vào bus bằng `loop.call_soon_threadsafe(bus.publish, topic, event)`.

`storage.py` (SQLite, bật WAL; thao tác ngắn, gọi trực tiếp được):

```sql
PRAGMA journal_mode=WAL;

CREATE TABLE IF NOT EXISTS telemetry(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts INTEGER NOT NULL, node_id TEXT NOT NULL,
  seq INTEGER, temperature REAL, humidity REAL);
CREATE INDEX IF NOT EXISTS idx_tel_node_ts ON telemetry(node_id, ts);

CREATE TABLE IF NOT EXISTS sync_cursor(
  target TEXT PRIMARY KEY, last_id INTEGER NOT NULL DEFAULT 0);

CREATE TABLE IF NOT EXISTS devices(
  node_id TEXT PRIMARY KEY, online INTEGER DEFAULT 0,
  last_seen INTEGER, last_seq INTEGER, lost_total INTEGER DEFAULT 0);

CREATE TABLE IF NOT EXISTS device_state(
  node_id TEXT, target INTEGER, value INTEGER, updated_at INTEGER,
  PRIMARY KEY(node_id, target));

CREATE TABLE IF NOT EXISTS config(
  key TEXT PRIMARY KEY, value TEXT, updated_at INTEGER, source TEXT);

CREATE TABLE IF NOT EXISTS commands(
  cmd_id INTEGER PRIMARY KEY, node_id TEXT, target INTEGER, value INTEGER,
  source TEXT, status INTEGER, retries INTEGER DEFAULT 0,
  created_at INTEGER, acked_at INTEGER);
```

Hàm cần có: `save_telemetry`, `get_after(last_id, limit)`, `get_cursor(target)`, `set_cursor(target, id)`, `upsert_device`, `set_state`, `get/set_config`, `next_cmd_id()` (lấy `MAX(cmd_id)+1` để không trùng sau khi khởi động lại), `log_command`.

Cấu hình theo node: khóa lưu dạng `node1:temp_high`; hàm `get_cfg(node_id, key)` tra `node:key` trước, không có thì rơi về `defaults` trong `config.yaml`.

**Xong khi:** `python -m app.main` chạy, test chèn/đọc telemetry và đọc/ghi con trỏ qua.

### Bước 2: Nhận dữ liệu từ MQTT local (`mqtt_local.py`, `tools/fake_node.py`)

- Kết nối Mosquitto, subscribe `site/+/telemetry`, `site/+/ack`, `site/+/status`, `site/hub/status`.
- Phân tích topic (`site/<node_id>/<loại>`), parse JSON, **kiểm tra khoảng hợp lệ** (nhiệt độ `[-40,125]`, độ ẩm `[0,100]`), sai thì ghi log và bỏ.
- Gắn `ts = int(time.time()*1000)`, lưu DB, phát `telemetry` lên bus.
- Phát hiện mất gói bằng `seq`:

```python
def check_seq(last: int | None, seq: int) -> tuple[int, bool]:
    """Trả về (số gói mất, có phải gói trùng)."""
    if last is None:
        return 0, False
    if seq == last:
        return 0, True           # trùng: bỏ
    if seq < last:
        return 0, False          # node khởi động lại: không tính mất gói
    return seq - last - 1, False
```

- Theo dõi online/offline: node không có gói nào trong `offline_after_s` thì đặt `online=0`, phát sự kiện `node_status`. Mất `site/hub/status` (LWT `offline`) thì coi mọi node offline.
- `fake_node.py`: giả lập một hoặc vài node gửi `{"seq","temperature","humidity"}` mỗi 5 giây (có tùy chọn bỏ gói, đặt lại `seq`) và trả lời `cmd` bằng `ack`.

**Xong khi:** chạy `fake_node`, gateway lưu được dữ liệu, log đúng số gói mất khi bạn cố ý bỏ gói.

### Bước 3: Điều khiển local (`control_engine.py`, `dispatcher.py`)

`control_engine.py` đọc luật từ cấu hình, mỗi telemetry mới thì đánh giá:

```python
def evaluate(rule: dict, value: float, on_t: float, off_t: float,
             current: bool | None) -> bool | None:
    """Hysteresis. Trả về trạng thái mong muốn, giữ nguyên nếu trong vùng chết."""
    if rule["direction"] == "above":
        if value > on_t:  return True
        if value < off_t: return False
    else:  # below
        if value < on_t:  return True
        if value > off_t: return False
    return current
```

Điều kiện gửi lệnh: trạng thái mong muốn khác trạng thái hiện tại trong `device_state`, đã qua `min_switch_interval_s` kể từ lần đổi trước, node đích đang online, và `mode == "auto"`. Lệnh sinh ra có `source="auto"`.

`dispatcher.py`, lõi logic:

```python
async def send(self, cmd: Command) -> int:
    if cmd.source == "auto" and self.cfg_mode() == "manual":
        return STATUS_REJECTED
    cmd.cmd_id = self.storage.next_cmd_id()
    fut = asyncio.get_running_loop().create_future()
    self.pending[cmd.cmd_id] = fut
    try:
        for attempt in range(1 + self.max_retries):
            self.mqtt.publish_cmd(cmd)                 # cùng cmd_id mỗi lần
            try:
                ack = await asyncio.wait_for(asyncio.shield(fut), self.ack_timeout)
                self.storage.log_command(cmd, ack.status, attempt)
                self.storage.set_state(ack.node_id, ack.target, ack.value)
                return ack.status
            except asyncio.TimeoutError:
                continue
        self.storage.log_command(cmd, STATUS_TIMEOUT, self.max_retries)
        return STATUS_TIMEOUT
    finally:
        self.pending.pop(cmd.cmd_id, None)
```

Một task riêng đọc sự kiện `ack` từ bus và gọi `fut.set_result(ack)` nếu `cmd_id` còn trong `pending`.

**Xong khi:** với `fake_node`, nhiệt độ giả vượt ngưỡng thì có lệnh, nhận ACK, trạng thái được cập nhật; không nhấp nháy trong vùng chết; chế độ `manual` chặn lệnh `auto`; mất ACK thì thử lại đúng số lần với cùng `cmd_id`. Viết test cho `evaluate`, `check_seq` và `dispatcher`.

### Bước 4: Kết nối ThingsBoard local (`cloud_bridge.py`)

Một lớp `CloudTarget` cho mỗi cloud, dùng chung code cho cả hai (chỉ khác cấu hình). Giao thức theo Gateway MQTT API:

| Việc | Topic | Payload |
|---|---|---|
| Khai báo node | `v1/gateway/connect` | `{"device":"node1"}` |
| Ngắt node | `v1/gateway/disconnect` | `{"device":"node1"}` |
| Telemetry | `v1/gateway/telemetry` | `{"node1":[{"ts":<ms>,"values":{...}}]}` |
| Client attributes | `v1/gateway/attributes` | `{"node1":{"khoa":giatri}}` |
| Telemetry của chính gateway | `v1/devices/me/telemetry` | `{"queue_size":0}` |
| Nhận RPC (subscribe) | `v1/gateway/rpc` | `{"device":"node1","data":{"id":1,"method":"...","params":{...}}}` |
| Trả lời RPC | `v1/gateway/rpc` | `{"device":"node1","id":1,"data":{"success":true}}` |
| Nhận shared attributes (subscribe) | `v1/gateway/attributes` | `{"device":"node1","data":{"temp_high":33}}` |
| Hỏi attributes | `v1/gateway/attributes/request` | `{"id":1,"device":"node1","client":false,"keys":["temp_high"]}` |
| Trả lời hỏi attributes (subscribe) | `v1/gateway/attributes/response` | `{"id":1,"device":"node1","values":{...}}` |

Khung với `paho-mqtt` 2.x (token là username, mật khẩu để trống):

```python
import json, threading
import paho.mqtt.client as mqtt

class CloudTarget:
    def __init__(self, name, host, port, token, tls=False):
        self.name, self.host, self.port = name, host, port
        self.known_nodes: set[str] = set()
        self.connected = threading.Event()
        c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"gw-{name}")
        c.username_pw_set(token)
        if tls:
            c.tls_set()
        c.reconnect_delay_set(min_delay=1, max_delay=60)
        c.on_connect, c.on_disconnect, c.on_message = (
            self._on_connect, self._on_disconnect, self._on_message)
        self.client = c

    def start(self):
        self.client.connect_async(self.host, self.port, keepalive=30)
        self.client.loop_start()

    def _on_connect(self, c, userdata, flags, reason_code, properties):
        if reason_code.is_failure:
            return                                    # ghi log, KHÔNG in token
        for t in ("v1/gateway/rpc", "v1/gateway/attributes",
                  "v1/gateway/attributes/response"):
            c.subscribe(t, qos=1)
        for node in self.known_nodes:                 # khai báo lại sau mỗi lần nối lại
            c.publish("v1/gateway/connect", json.dumps({"device": node}), qos=1)
        self.connected.set()

    def _on_disconnect(self, c, userdata, flags, reason_code, properties):
        self.connected.clear()

    def declare_node(self, node_id: str):
        self.known_nodes.add(node_id)
        if self.connected.is_set():
            self.client.publish("v1/gateway/connect",
                                json.dumps({"device": node_id}), qos=1)

    def publish_telemetry(self, batch: dict) -> bool:
        """Chạy trong thread (asyncio.to_thread). True khi broker đã xác nhận (PUBACK)."""
        if not self.connected.is_set():
            return False
        try:
            info = self.client.publish("v1/gateway/telemetry",
                                       json.dumps(batch), qos=1)
            info.wait_for_publish(timeout=10)
            return info.is_published()
        except Exception:
            return False
```

`_on_message` phân loại theo topic, đưa RPC và attributes vào event loop bằng `asyncio.run_coroutine_threadsafe(...)` hoặc `loop.call_soon_threadsafe(...)`.

Xử lý RPC (sẽ nối trong bước 6): phương thức đề xuất `setTarget` với `{"target":1,"value":1}` và `setMode` với `{"mode":"auto"}` (chốt tên với bạn làm CoreIOT, mục 2.4 của `team_agreements.md`). Tạo `Command(source=f"cloud:{name}")`, `await dispatcher.send(cmd)`, rồi trả lời `{"success": status==0, "status": status}` đúng `id`.

**Xong khi:** gateway kết nối ThingsBoard local, node con tự hiện ra, telemetry của `fake_node` xuất hiện trên giao diện.

### Bước 5: Đồng bộ lưu rồi gửi (`sync.py`)

Mỗi cloud có một task đồng bộ độc lập:

```python
async def sync_loop(target: CloudTarget, storage, cfg):
    while True:
        if not target.connected.is_set():
            await asyncio.sleep(2)
            continue
        last = storage.get_cursor(target.name)
        rows = storage.get_after(last, cfg["batch_size"])
        if not rows:
            await asyncio.sleep(cfg["idle_sleep_s"])
            continue
        batch: dict[str, list] = {}
        for r in rows:
            batch.setdefault(r["node_id"], []).append(
                {"ts": r["ts"],
                 "values": {"temperature": r["temperature"],
                            "humidity": r["humidity"]}})
        ok = await asyncio.to_thread(target.publish_telemetry, batch)
        if ok:
            storage.set_cursor(target.name, rows[-1]["id"])    # chỉ tiến sau khi PUBACK
        else:
            await asyncio.sleep(2)
```

Lưu ý:
- Con trỏ chỉ tiến **sau khi broker xác nhận**, nên mất kết nối giữa chừng chỉ gây gửi lại một lô, không mất dữ liệu. Trùng điểm (cùng `ts`) trên ThingsBoard được ghi đè nên không gây lỗi.
- Giữ `ts` gốc khi đẩy bù. Bên CoreIOT cần luật bỏ qua bản tin cũ khi cảnh báo (mục 2.7 của `team_agreements.md`).
- Tách `sync_loop` theo từng cloud, nên dùng chung một lô lệnh `get_after` nhưng khác con trỏ.
- Dọn dữ liệu cũ: khi mọi cloud đã vượt qua một `id`, có thể xóa bản ghi cũ hơn N ngày (tùy chọn).
- Tốc độ: nếu cloud giới hạn số bản tin mỗi giây, giảm `batch_size` hoặc thêm `await asyncio.sleep` giữa các lô.

**Xong khi:** `docker stop <tên container ThingsBoard>` một lúc, local vẫn điều khiển bình thường, hàng đợi tăng; bật lại thì dữ liệu được đẩy bù đủ, đúng thứ tự, đồ thị ThingsBoard không còn khoảng trống.

### Bước 6: Nhận RPC, cấu hình và trạng thái gateway

- **RPC**: xử lý như mục Bước 4, cả hai cloud đều có thể gửi lệnh, chỉ `coreiot` đồng bộ cấu hình.
- **Shared attributes** (chỉ cloud có `sync_config: true`): khi nhận `{"device":"node1","data":{"temp_high":33}}`, kiểm tra khóa nằm trong danh sách cho phép (`temp_high`, `temp_low`, `hum_high`, `hum_low`, `mode`), kiểm tra kiểu và khoảng giá trị, ghi vào bảng `config` với khóa `node1:temp_high` và `source="cloud:coreiot"`, rồi báo lại bằng client attributes (ví dụ `applied_temp_high`) để dashboard thấy giá trị đã được áp dụng. Tên khóa báo lại chốt với bạn làm CoreIOT.
- **Đồng bộ khi vừa nối lại**: gửi `v1/gateway/attributes/request` cho từng node để lấy cấu hình hiện tại, vì có thể đã đổi lúc gateway mất mạng.
- **Heartbeat** mỗi `heartbeat_s` giây, qua `v1/devices/me/telemetry` của device gateway: `nodes_online`, `uptime_s`, `queue_size` (`MAX(id)` của telemetry trừ con trỏ của cloud đó), `last_sync_ts`.
- **Trạng thái node**: khi node offline thì `v1/gateway/disconnect`, online lại thì `v1/gateway/connect`.
- **Trạng thái thiết bị chấp hành**: sau mỗi ACK, báo client attributes theo `target` (tên khóa chốt sau khi có bảng `target`).

**Xong khi:** đổi ngưỡng trên CoreIOT thì gateway áp dụng trong vài giây, `applied_*` hiện đúng trên dashboard, và bấm nút RPC trên dashboard thì `fake_node` đổi trạng thái.

### Bước 7: Thêm CoreIOT

Nếu `CloudTarget` đã chạy tốt với ThingsBoard local thì CoreIOT chỉ là thêm một mục trong `clouds`. Vì hai nền tảng có thể khác nhau ở chi tiết, hãy kiểm tra từng thứ trên CoreIOT trước khi ghép với bạn làm dashboard:

1. Kết nối được, token đúng, `v1/gateway/connect` tạo được node con.
2. Telemetry hiện trên CoreIOT.
3. RPC từ dashboard đến được gateway và nhận được trả lời.
4. Shared attributes đến được gateway, `applied_*` quay lại.
5. Rút mạng Internet rồi cắm lại: dữ liệu được đẩy bù cho CoreIOT, còn ThingsBoard local vẫn nhận dữ liệu suốt thời gian đó.

### Bước 8: Kiểm thử và minh chứng

| # | Kịch bản | Kết quả cần chụp/ghi log | Yếu tố |
|---|---|---|---|
| 1 | Telemetry từ node đến gateway, lên cả hai cloud | Log gateway, ảnh hai dashboard cùng số liệu | T08, N07 |
| 2 | Lệnh từ dashboard CoreIOT xuống thiết bị, có ACK | Log RPC và ACK, độ trễ | T08, T15 |
| 3 | Đổi ngưỡng trên CoreIOT, gateway áp dụng | Log, ảnh `applied_*` | T15 |
| 4 | Rút Internet: tự điều khiển, hàng đợi tăng, đẩy bù khi có lại | Log, số bản ghi gửi bù, thời gian đẩy bù | T08, T15 |
| 5 | Tắt riêng ThingsBoard local hoặc riêng CoreIOT | Cloud còn lại không bị ảnh hưởng | T15, N07 |
| 6 | Tắt node, tắt hub | Trạng thái offline đúng trên cloud | T08 |
| 7 | Khởi động lại gateway | Cấu hình và con trỏ đồng bộ được khôi phục | T08, T15 |

Số liệu để đo và ghi vào báo cáo: độ trễ lệnh từ dashboard đến ACK (`commands.acked_at - created_at`), thời gian đẩy hết hàng đợi sau mất mạng, tỷ lệ mất gói từ `seq` (`lost_total`), kích thước hàng đợi theo thời gian. Câu SQL kiểm tra hàng đợi:

```sql
SELECT c.target, (SELECT MAX(id) FROM telemetry) - c.last_id AS dang_cho
FROM sync_cursor c;
```

## 4. Thứ tự làm tóm tắt

`Bước 1 → 2 → 3` chạy hoàn toàn với `fake_node` và Mosquitto, không cần cloud. `Bước 4 → 5` dùng ThingsBoard local làm nơi thử Gateway API. `Bước 6 → 7` thêm RPC, cấu hình và CoreIOT. `Bước 8` thu minh chứng.

## 5. Điểm cần chú ý khi code

- Thread của `paho` và event loop của `asyncio` là hai thế giới: không gọi hàm `async` từ callback `paho`, dùng `call_soon_threadsafe` hoặc `run_coroutine_threadsafe`.
- Sau mỗi lần cloud nối lại, phải khai báo lại các node (`v1/gateway/connect`) và subscribe lại các topic. Làm trong `_on_connect`.
- Không in token hoặc mật khẩu ra log. `config.yaml` nằm trong `.gitignore`.
- Mỗi task (control, dispatcher, hai `sync_loop`) bắt ngoại lệ ở vòng lặp ngoài và ghi log, để một lỗi không làm sập cả gateway.
- Dùng `ts` mili-giây UTC xuyên suốt.

## 6. Rủi ro và phương án dự phòng

| Rủi ro | Cách xử lý |
|---|---|
| CoreIOT không cho dùng Gateway API hoặc không tạo được node con | Chuyển sang chế độ mỗi node là một device có token riêng, publish lên `v1/devices/me/telemetry` bằng một kết nối riêng cho từng node. Xem lại cách LAB1 đã làm |
| CoreIOT giới hạn tốc độ bản tin | Giảm `batch_size`, tăng khoảng nghỉ giữa các lô; gộp nhiều điểm vào một bản tin |
| Mất mạng lâu, DB phình to | Dọn bản ghi đã đồng bộ cho mọi cloud và cũ hơn N ngày |
| Đồng hồ máy gateway sai | Bật đồng bộ NTP trên máy gateway, vì `ts` do gateway gắn |
| Tên khóa attributes lệch với dashboard của bạn làm CoreIOT | Chốt các mục 2.1 đến 2.10 trong `team_agreements.md` trước bước 6 |

## 7. Tài liệu cũ cần cập nhật theo bản này

- `AGENTS.md` và `gateway_structure.md`: bỏ `api.py`, `web/` (hoãn); bảng `telemetry` dùng cột `temperature`, `humidity` thay vì dạng khóa-giá trị; cờ `synced` thay bằng bảng `sync_cursor`; thêm danh sách `clouds` và `rules` vào cấu hình.
- `system_overview.md`: thêm ThingsBoard local như một đích cloud thứ hai.
