# Hướng dẫn khởi tạo cấu trúc IoT Gateway local (v2)

Bản này bám theo `docs/mqtt_contract.md` (ESP sensor ↔ ESP#2 hub ↔ MQTT ↔ gateway). Mục tiêu: sau khi làm xong hướng dẫn, chạy `python -m app.main` được, Mosquitto nhận và phát tin được, và mọi file đã có chỗ đặt.

## 1. Gateway chạy ở đâu, firmware chạy ở đâu

| Chạy trên PC / Raspberry Pi | Nạp vào ESP32 (PlatformIO) |
|---|---|
| Thư mục `gateway/` (Python), Mosquitto, web điều khiển local | `src/`, `include/`, `lib/` (ESP sensor), `ESP#2/` (hub ESP-NOW ↔ MQTT) |

Hai bên chỉ gặp nhau ở `docs/mqtt_contract.md`.

## 2. Chuẩn bị môi trường

- Python 3.11 trở lên.
- Mosquitto (MQTT broker) cài trên cùng máy gateway.
- Git, VS Code.

## 3. Cây thư mục

```
CO3037_IOT_261_BTL/
├─ src/ include/ lib/ ESP#2/            # firmware (thành viên khác)
├─ docs/
│  └─ mqtt_contract.md                  # hợp đồng giao tiếp
└─ gateway/
   ├─ app/
   │  ├─ __init__.py
   │  ├─ main.py                        # khởi chạy các task asyncio
   │  ├─ config.py                      # đọc config.yaml
   │  ├─ models.py                      # Telemetry, Ack, Command, NodeStatus, ConfigSet
   │  ├─ bus.py                         # event bus nội bộ (asyncio.Queue)
   │  ├─ storage.py                     # SQLite, hàng đợi đồng bộ
   │  ├─ mqtt_local.py                  # site/+/telemetry|ack|status, gửi cmd
   │  ├─ control_engine.py              # hysteresis, auto/manual
   │  ├─ dispatcher.py                  # cmd_id, chờ ack, thử lại
   │  ├─ cloud_bridge.py                # Gateway MQTT API lên CoreIOT
   │  ├─ sync.py                        # đẩy bù, đồng bộ cấu hình, heartbeat
   │  ├─ api.py                         # FastAPI REST + WebSocket
   │  └─ web/
   │     ├─ index.html
   │     ├─ app.js
   │     └─ style.css
   ├─ deploy/
   │  └─ mosquitto.conf                 # cấu hình broker mẫu
   ├─ tools/
   │  └─ fake_node.py                   # giả lập node + hub
   ├─ tests/
   │  ├─ test_storage.py
   │  ├─ test_control_engine.py
   │  ├─ test_dispatcher.py
   │  └─ test_sync.py
   ├─ data/.gitkeep                     # SQLite, log (không commit nội dung)
   ├─ config.example.yaml               # mẫu cấu hình (commit)
   ├─ config.yaml                       # cấu hình thật, có token (KHÔNG commit)
   ├─ requirements.txt
   └─ README.md
```

## 4. Tạo cấu trúc

Chạy từ gốc repo.

Bash / Git Bash / macOS / Linux:

```bash
mkdir -p docs gateway/app/web gateway/deploy gateway/tools gateway/tests gateway/data

touch docs/mqtt_contract.md
touch gateway/app/{__init__,main,config,models,bus,storage,mqtt_local,control_engine,dispatcher,cloud_bridge,sync,api}.py
touch gateway/app/web/{index.html,app.js,style.css}
touch gateway/deploy/mosquitto.conf
touch gateway/tools/fake_node.py
touch gateway/tests/test_{storage,control_engine,dispatcher,sync}.py
touch gateway/data/.gitkeep gateway/config.example.yaml gateway/requirements.txt gateway/README.md
```

PowerShell:

```powershell
"docs","gateway/app/web","gateway/deploy","gateway/tools","gateway/tests","gateway/data" | ForEach-Object { New-Item -ItemType Directory -Force $_ }

New-Item -ItemType File -Force docs/mqtt_contract.md
"__init__","main","config","models","bus","storage","mqtt_local","control_engine","dispatcher","cloud_bridge","sync","api" | ForEach-Object { New-Item -ItemType File -Force "gateway/app/$_.py" }
"index.html","app.js","style.css" | ForEach-Object { New-Item -ItemType File -Force "gateway/app/web/$_" }
New-Item -ItemType File -Force gateway/deploy/mosquitto.conf
New-Item -ItemType File -Force gateway/tools/fake_node.py
"storage","control_engine","dispatcher","sync" | ForEach-Object { New-Item -ItemType File -Force "gateway/tests/test_$_.py" }
"gateway/data/.gitkeep","gateway/config.example.yaml","gateway/requirements.txt","gateway/README.md" | ForEach-Object { New-Item -ItemType File -Force $_ }
```

Sau đó chép `mqtt_contract.md` đã có vào `docs/`.

## 5. `.gitignore` (thêm vào file ở gốc repo)

```
.venv/
__pycache__/
.pytest_cache/
*.db
*.db-wal
*.db-shm
gateway/config.yaml
gateway/data/*
!gateway/data/.gitkeep
```

Token CoreIOT và mật khẩu MQTT chỉ nằm trong `config.yaml`. Repo public mà lộ token là mất quyền kiểm soát thiết bị trên CoreIOT.

## 6. Nội dung các file khởi đầu

### `gateway/requirements.txt`

```
paho-mqtt>=2.0
fastapi
uvicorn[standard]
pyyaml
pytest
pytest-asyncio
```

Dùng `paho-mqtt` (chạy thread riêng, đẩy sự kiện vào asyncio bằng `loop.call_soon_threadsafe`). Cách này chạy ổn trên cả Windows lẫn Linux. Thư viện `aiomqtt` viết async thuần nhưng trên Windows cần đổi event loop sang `SelectorEventLoop`, dễ vướng.

### `gateway/config.example.yaml`

```yaml
mqtt_local:
  host: 127.0.0.1
  port: 1883
  username: gateway
  password: CHANGE_ME

coreiot:
  host: CHANGE_ME          # địa chỉ server CoreIOT
  port: 1883
  access_token: CHANGE_ME  # token của device gateway

nodes:
  - id: 1
    node_id: node1
    offline_after_s: 15    # 3 x chu kỳ gửi

targets:                   # khớp bảng target trong mqtt_contract.md
  1: { name: TBD }
  2: { name: TBD }

control:
  mode: auto               # auto | manual
  temp_high: 32.0
  temp_low: 30.0
  hum_low: 60
  hum_high: 80
  min_switch_interval_s: 30

dispatcher:
  ack_timeout_s: 1.0
  max_retries: 3

storage:
  db_path: data/gateway.db

api:
  host: 0.0.0.0
  port: 8000
```

### `gateway/deploy/mosquitto.conf`

```
listener 1883
allow_anonymous false
password_file /etc/mosquitto/passwd
persistence true
```

Mosquitto 2.x mặc định chỉ lắng nghe `localhost`. Phải có dòng `listener 1883` thì ESP32 trong mạng LAN mới kết nối được. Tạo user bằng `mosquitto_passwd -c <file passwd> gateway`. Khi mới thử nghiệm có thể tạm đặt `allow_anonymous true`, nhưng phải bật lại xác thực trước khi demo.

### `gateway/app/config.py`

```python
from pathlib import Path
import yaml

def load_config(path: str = "config.yaml") -> dict:
    p = Path(path)
    if not p.exists():
        p = Path("config.example.yaml")   # chỉ để chạy thử khi chưa có config thật
    return yaml.safe_load(p.read_text(encoding="utf-8"))
```

### `gateway/app/main.py` (bản tối thiểu)

```python
import asyncio
import logging

from app.config import load_config


async def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    cfg = load_config()
    log = logging.getLogger("gateway")
    log.info("Gateway khoi dong, broker=%s:%s",
             cfg["mqtt_local"]["host"], cfg["mqtt_local"]["port"])
    await asyncio.Event().wait()   # giữ process sống, các task sẽ thêm sau


if __name__ == "__main__":
    asyncio.run(main())
```

## 7. Chạy thử khung

```bash
cd gateway
python -m venv .venv
# Windows: .venv\Scripts\activate    |   Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt
cp config.example.yaml config.yaml     # PowerShell: Copy-Item config.example.yaml config.yaml
python -m app.main
```

Kết quả mong đợi: log "Gateway khoi dong, broker=127.0.0.1:1883".

Kiểm tra broker bằng hai cửa sổ terminal:

```bash
mosquitto_sub -h 127.0.0.1 -t 'site/#' -v
mosquitto_pub -h 127.0.0.1 -t 'site/node1/telemetry' -m '{"seq":1,"temperature":29.4,"humidity":71.2}'
```

(Thêm `-u gateway -P <mật khẩu>` nếu đã bật xác thực.) Cửa sổ `sub` hiện đúng bản tin là broker hoạt động.

## 8. Thứ tự điền nội dung từng file

| Bước | File | Xong khi |
|---|---|---|
| 1 | `models.py`, `bus.py` | dataclass khớp contract (`seq`, `cmd_id`, `target`, `value`, `status`) |
| 2 | `storage.py`, `tests/test_storage.py` | chèn, đọc, đánh dấu `synced` qua test |
| 3 | `mqtt_local.py`, `tools/fake_node.py` | node giả gửi telemetry, gateway nhận và lưu |
| 4 | `control_engine.py`, `dispatcher.py` | vượt ngưỡng thì ra lệnh, nhận `ack`, ghi trạng thái |
| 5 | `cloud_bridge.py` | điều khiển được từ dashboard CoreIOT |
| 6 | `sync.py` | mất mạng rồi có lại thì dữ liệu được đẩy bù |
| 7 | `api.py`, `web/` | UI local và dashboard CoreIOT hiển thị cùng trạng thái |
| 8 | `README.md`, tests còn lại | đủ minh chứng cho T08, T10, T15 |

## 9. Commit đầu tiên

```bash
git add docs gateway .gitignore
git commit -m "gateway: khoi tao cau truc, config mau va contract MQTT"
```

Commit nhỏ và đều, vì đề bài xét lịch sử commit của từng thành viên. Kiểm tra `git status` để chắc `gateway/config.yaml` không nằm trong danh sách file sẽ commit.
