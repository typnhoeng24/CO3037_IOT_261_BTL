from dataclasses import dataclass

# Trạng thái ACK từ node (theo mqtt_contract.md)
STATUS_OK = 0
STATUS_BUSY = 1
STATUS_TARGET_INVALID = 2
STATUS_FAILED = 3

# Trạng thái nội bộ của gateway
STATUS_REJECTED = 10
STATUS_TIMEOUT = 11


@dataclass
class Telemetry:
    node_id: str
    ts: int            # mili-giây epoch UTC, gateway gắn khi nhận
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
    value: int
    ts: int
