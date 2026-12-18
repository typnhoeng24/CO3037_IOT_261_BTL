"""Configuration loader and shared defaults for the CoreIOT Mock Gateway."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

try:
    from dotenv import load_dotenv
except ImportError:  # pragma: no cover - fallback when dotenv is not yet installed
    def load_dotenv(*_args: object, **_kwargs: object) -> bool:
        return False


# Default sensor & control parameters (matching PLAN.md section 3.2 & 3.3)
DEFAULT_MODE: str = "auto"
DEFAULT_CTRL_T_ON: float = 28.0
DEFAULT_CTRL_T_MAX: float = 34.0
DEFAULT_CTRL_HYST: float = 1.0
DEFAULT_TEMPERATURE: float = 30.0
DEFAULT_HUMIDITY: float = 65.0

FAN_MIN_DUTY: int = 50
FAN_MAX_DUTY: int = 100
FAN_DUTY_STEP: int = 5
FAILSAFE_FAN_DUTY: int = 50

# Shared attribute keys synchronized with CoreIOT
CONTROL_SHARED_KEYS: tuple[str, ...] = (
    "mode",
    "ctrl_t_on",
    "ctrl_t_max",
    "ctrl_hyst",
)
IGNORED_ALARM_KEYS: tuple[str, ...] = (
    "alarm_temp_high",
    "alarm_hum_high",
)

DEFAULT_ENV_PATH: Path = Path(__file__).resolve().parent / ".env"


@dataclass(frozen=True)
class GatewayConfig:
    """Runtime MQTT connection and scheduling configuration."""

    host: str = "app.coreiot.io"
    port: int = 1883
    token: str = ""
    gateway_device: str = "iot-gateway"
    child_device: str = "node1"
    telemetry_interval_s: float = 2.0
    heartbeat_interval_s: float = 10.0


def load_config(env_path: Path | str | None = None) -> GatewayConfig:
    """Load GatewayConfig from environment variables and an optional .env file."""
    target_env = Path(env_path) if env_path is not None else DEFAULT_ENV_PATH
    if target_env.is_file():
        load_dotenv(dotenv_path=target_env, override=False)

    return GatewayConfig(
        host=os.getenv("COREIOT_HOST", "app.coreiot.io").strip() or "app.coreiot.io",
        port=int(os.getenv("COREIOT_PORT", "1883")),
        token=os.getenv("COREIOT_TOKEN", "").strip(),
        gateway_device=os.getenv("GATEWAY_DEVICE_NAME", "iot-gateway").strip() or "iot-gateway",
        child_device=os.getenv("CHILD_DEVICE_NAME", "node1").strip() or "node1",
        telemetry_interval_s=float(os.getenv("TELEMETRY_INTERVAL_S", "2.0")),
        heartbeat_interval_s=float(os.getenv("HEARTBEAT_INTERVAL_S", "10.0")),
    )
