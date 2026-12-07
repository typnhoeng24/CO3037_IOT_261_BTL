from dataclasses import dataclass

# Trạng thái điều khiển do node báo (mqtt_contract.md v0.3 mục 5)
STATE_OK = "ok"
STATE_FAILSAFE = "failsafe"
VALID_NODE_STATES = frozenset({STATE_OK, STATE_FAILSAFE})

# Kết quả ACK từ node (mqtt_contract.md v0.3 mục 4.3)
RESULT_APPLIED = "applied"
RESULT_INVALID = "invalid"
VALID_ACK_RESULTS = frozenset({RESULT_APPLIED, RESULT_INVALID})

# Kết quả nội bộ của gateway
RESULT_TIMEOUT = "timeout"
RESULT_REJECTED = "rejected"
RESULT_SUPERSEDED = "superseded"


@dataclass
class Telemetry:
    node_id: str
    ts: int                    # mili-giây epoch UTC, gateway gắn khi nhận
    reading_id: int
    temperature: float
    humidity: float
    applied_value: int = 0     # % quạt thực tế (0-100)
    state: str = STATE_OK      # "ok" | "failsafe"


@dataclass
class Ack:
    node_id: str
    cmd_id: int
    target: int
    result: str                # "applied" | "invalid"
    applied_value: int         # % quạt sau khi xử lý lệnh (0-100)
    state: str                 # "ok" | "failsafe"


@dataclass
class Command:
    node_id: str
    target: int
    value: int                 # %, 0-100, giá trị tuyệt đối
    source: str                # "auto" | "lease" | "cloud:<tên>" | "manual"
    ttl_s: int = 6
    cmd_id: int = 0
    wait_ack: bool = True      # False cho lệnh gia hạn lease


@dataclass
class CommandResult:
    cmd_id: int
    result: str                # applied | invalid | timeout | rejected | superseded
    applied_value: int | None = None
    state: str | None = None
    retries: int = 0
    latency_ms: int = 0

    @property
    def success(self) -> bool:
        return self.result == RESULT_APPLIED


@dataclass
class NodeStatus:
    node_id: str
    online: bool
    ts: int
    reason: str = ""


@dataclass
class ActuatorState:
    node_id: str
    target: int
    value: int                 # 0-100 %
    state: str                 # "ok" | "failsafe"
    ts: int
