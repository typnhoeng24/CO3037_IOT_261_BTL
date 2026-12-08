"""Fan control logic, RPC handling, and cloud/local attribute sync for node1."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from coreiot.mock_gateway.config import (
    CONTROL_SHARED_KEYS,
    DEFAULT_CTRL_HYST,
    DEFAULT_CTRL_T_MAX,
    DEFAULT_CTRL_T_ON,
    DEFAULT_HUMIDITY,
    DEFAULT_MODE,
    DEFAULT_TEMPERATURE,
    FAILSAFE_FAN_DUTY,
    FAN_DUTY_STEP,
    FAN_MAX_DUTY,
    FAN_MIN_DUTY,
)

VALID_MODES: tuple[str, ...] = ("auto", "manual")
VALID_STATUSES: tuple[str, ...] = ("online", "offline")
VALID_NODE_STATES: tuple[str, ...] = ("ok", "failsafe")
_FLOAT_TOL: float = 1e-6


@dataclass
class NodeState:
    """Mutable runtime state of child device node1."""

    temperature: float = DEFAULT_TEMPERATURE
    humidity: float = DEFAULT_HUMIDITY
    fan_duty: int = 0
    mode: str = DEFAULT_MODE
    ctrl_t_on: float = DEFAULT_CTRL_T_ON
    ctrl_t_max: float = DEFAULT_CTRL_T_MAX
    ctrl_hyst: float = DEFAULT_CTRL_HYST
    status: str = "online"
    node_state: str = "ok"

    def to_telemetry_values(self) -> dict[str, Any]:
        """Return telemetry payload values matching the MQTT contract."""
        return {
            "temperature": round(self.temperature, 2),
            "humidity": round(self.humidity, 2),
            "fan_duty": self.fan_duty,
        }

    def to_client_attributes(self) -> dict[str, Any]:
        """Return full Client Attributes snapshot for node1."""
        return {
            "status": self.status,
            "fan_duty": self.fan_duty,
            "node_state": self.node_state,
            "applied_mode": self.mode,
            "applied_ctrl_t_on": self.ctrl_t_on,
            "applied_ctrl_t_max": self.ctrl_t_max,
            "applied_ctrl_hyst": self.ctrl_hyst,
        }


class FanController:
    """Implements auto/manual fan control, RPC commands, and anti-loop sync."""

    def __init__(
        self,
        state: NodeState | None = None,
        auto_recompute: bool = True,
    ) -> None:
        self.state: NodeState = state if state is not None else NodeState()
        self._last_rpc_client_attrs: dict[str, Any] = {}

        if self.state.node_state == "failsafe":
            self.state.fan_duty = FAILSAFE_FAN_DUTY
        elif auto_recompute and self.state.mode == "auto":
            self.state.fan_duty = self.compute_auto_duty(self.state.temperature)

    def compute_auto_duty(
        self,
        temperature: float,
        current_duty: int | None = None,
    ) -> int:
        """Compute auto-mode fan_duty using hysteresis and 5%-step linear interpolation.

        Rules (PLAN.md section 3.3):
        - T <= ctrl_t_on - ctrl_hyst: fan off (0).
        - ctrl_t_on - ctrl_hyst < T < ctrl_t_on: keep state (0 if off, 50 if running).
        - T >= ctrl_t_on: linear interpolation from 50% (ctrl_t_on) to 100% (ctrl_t_max),
          rounded to 5% steps and clamped to [50, 100].
        """
        prev_duty = self.state.fan_duty if current_duty is None else current_duty
        t_on = self.state.ctrl_t_on
        t_max = self.state.ctrl_t_max
        t_off = t_on - self.state.ctrl_hyst

        if temperature <= t_off + _FLOAT_TOL:
            return 0

        if temperature < t_on - _FLOAT_TOL:
            return FAN_MIN_DUTY if prev_duty > 0 else 0

        if t_max <= t_on:
            return FAN_MAX_DUTY

        ratio = (temperature - t_on) / (t_max - t_on)
        ratio = max(0.0, min(1.0, ratio))
        raw_duty = FAN_MIN_DUTY + ratio * (FAN_MAX_DUTY - FAN_MIN_DUTY)
        stepped = int(round(raw_duty / FAN_DUTY_STEP) * FAN_DUTY_STEP)
        return max(FAN_MIN_DUTY, min(FAN_MAX_DUTY, stepped))

    def update_temperature(self, temperature: float) -> dict[str, Any]:
        """Update temperature and recompute fan_duty if in auto & ok state.

        Returns changed client attributes (empty dict if fan_duty did not change).
        """
        self.state.temperature = float(temperature)
        if self.state.node_state == "ok" and self.state.mode == "auto":
            return self._recompute_auto_duty()
        return {}

    def update_humidity(self, humidity: float) -> None:
        """Update current humidity reading."""
        self.state.humidity = float(humidity)

    def set_status(self, status: str) -> dict[str, Any]:
        """Set device online/offline status; return changed client attributes."""
        normalized = str(status).strip().lower()
        if normalized not in VALID_STATUSES:
            raise ValueError(f"Invalid status {status!r}; expected one of {VALID_STATUSES}")
        if self.state.status == normalized:
            return {}
        self.state.status = normalized
        return {"status": normalized}

    def set_node_state(self, node_state: str) -> dict[str, Any]:
        """Set node_state ('ok' or 'failsafe'); return changed client attributes."""
        normalized = str(node_state).strip().lower()
        if normalized not in VALID_NODE_STATES:
            raise ValueError(
                f"Invalid node_state {node_state!r}; expected one of {VALID_NODE_STATES}"
            )

        changed: dict[str, Any] = {}
        if self.state.node_state != normalized:
            self.state.node_state = normalized
            changed["node_state"] = normalized

        if normalized == "failsafe":
            if self.state.fan_duty != FAILSAFE_FAN_DUTY:
                self.state.fan_duty = FAILSAFE_FAN_DUTY
                changed["fan_duty"] = FAILSAFE_FAN_DUTY
        elif self.state.mode == "auto":
            changed.update(self._recompute_auto_duty())

        return changed

    def pop_last_rpc_client_attrs(self) -> dict[str, Any]:
        """Return and clear client attributes changed by the most recent RPC call."""
        attrs = dict(self._last_rpc_client_attrs)
        self._last_rpc_client_attrs.clear()
        return attrs

    def handle_rpc(self, method: str, params: dict[str, Any] | None) -> dict[str, Any]:
        """Handle CoreIOT RPC commands (setTarget, setMode) and return response dict."""
        self._last_rpc_client_attrs = {}
        payload = params if isinstance(params, dict) else {}

        if method == "setTarget":
            return self._handle_set_target(payload)
        if method == "setMode":
            return self._handle_set_mode(payload)

        return self._rpc_response(success=False, result="unknown_method")

    def update_from_cloud(self, shared_attrs: dict[str, Any]) -> dict[str, Any]:
        """Apply Shared Attributes pushed from CoreIOT with anti-loop protection.

        - Ignores alarm keys (alarm_temp_high, alarm_hum_high) and unknown keys.
        - Skips keys whose values already match local state so applied_* is not re-emitted.
        - Returns Client Attributes dict to publish (applied_* and fan_duty if changed).
        """
        if not isinstance(shared_attrs, dict):
            return {}

        changed: dict[str, Any] = {}
        for key in CONTROL_SHARED_KEYS:
            if key not in shared_attrs:
                continue
            raw_value = shared_attrs[key]
            try:
                normalized = self._normalize_control_value(key, raw_value)
            except ValueError:
                continue

            if self._is_same_control_value(key, normalized):
                continue

            setattr(self.state, key, normalized)
            changed[f"applied_{key}"] = normalized

        if changed and self.state.node_state == "ok" and self.state.mode == "auto":
            changed.update(self._recompute_auto_duty())

        return changed

    def update_from_local(self, key: str, value: Any) -> dict[str, Any]:
        """Apply a local configuration change (e.g. local web UI / CLI local_cfg).

        Returns Client Attributes dict (applied_<key> and fan_duty if changed),
        or empty dict if the new value equals the current value.
        """
        if key not in CONTROL_SHARED_KEYS:
            raise ValueError(
                f"Unsupported local config key {key!r}; expected one of {CONTROL_SHARED_KEYS}"
            )

        normalized = self._normalize_control_value(key, value)
        if self._is_same_control_value(key, normalized):
            return {}

        setattr(self.state, key, normalized)
        changed: dict[str, Any] = {f"applied_{key}": normalized}

        if self.state.node_state == "ok" and self.state.mode == "auto":
            changed.update(self._recompute_auto_duty())

        return changed

    def _handle_set_target(self, params: dict[str, Any]) -> dict[str, Any]:
        target = params.get("target")
        raw_value = params.get("value")

        if isinstance(target, bool) or target != 1:
            return self._rpc_response(success=False, result="invalid_target")

        if isinstance(raw_value, bool) or not isinstance(raw_value, (int, float)):
            return self._rpc_response(success=False, result="invalid_value")

        if raw_value < 0 or raw_value > FAN_MAX_DUTY:
            return self._rpc_response(success=False, result="invalid_value")

        duty = int(round(raw_value))
        changed: dict[str, Any] = {}

        if self.state.mode != "manual":
            self.state.mode = "manual"
            changed["applied_mode"] = "manual"

        if self.state.fan_duty != duty:
            self.state.fan_duty = duty
            changed["fan_duty"] = duty

        self._last_rpc_client_attrs = changed
        return self._rpc_response(success=True, result="applied")

    def _handle_set_mode(self, params: dict[str, Any]) -> dict[str, Any]:
        raw_mode = params.get("mode")
        if not isinstance(raw_mode, str):
            return self._rpc_response(success=False, result="invalid_mode")

        mode = raw_mode.strip().lower()
        if mode not in VALID_MODES:
            return self._rpc_response(success=False, result="invalid_mode")

        changed: dict[str, Any] = {}
        if self.state.mode != mode:
            self.state.mode = mode
            changed["applied_mode"] = mode

        if mode == "auto" and self.state.node_state == "ok":
            changed.update(self._recompute_auto_duty())

        self._last_rpc_client_attrs = changed
        return self._rpc_response(success=True, result="applied")

    def _recompute_auto_duty(self) -> dict[str, Any]:
        new_duty = self.compute_auto_duty(self.state.temperature)
        if new_duty != self.state.fan_duty:
            self.state.fan_duty = new_duty
            return {"fan_duty": new_duty}
        return {}

    def _normalize_control_value(self, key: str, value: Any) -> str | float:
        if key == "mode":
            if not isinstance(value, str):
                raise ValueError(f"Invalid mode {value!r}")
            normalized = value.strip().lower()
            if normalized not in VALID_MODES:
                raise ValueError(f"Invalid mode {value!r}; expected one of {VALID_MODES}")
            return normalized

        if isinstance(value, bool):
            raise ValueError(f"Invalid numeric value for {key}: {value!r}")
        try:
            numeric = float(value)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Invalid numeric value for {key}: {value!r}") from exc

        if math.isnan(numeric) or math.isinf(numeric):
            raise ValueError(f"Non-finite numeric value for {key}: {value!r}")
        if key == "ctrl_hyst" and numeric < 0.0:
            raise ValueError(f"ctrl_hyst must be non-negative, got {numeric}")
        return numeric

    def _is_same_control_value(self, key: str, value: str | float) -> bool:
        current = getattr(self.state, key)
        if key == "mode":
            return current == value
        return math.isclose(float(current), float(value), abs_tol=_FLOAT_TOL)

    def _rpc_response(self, *, success: bool, result: str) -> dict[str, Any]:
        return {
            "success": success,
            "result": result,
            "applied_value": self.state.fan_duty,
            "state": self.state.node_state,
            "mode": self.state.mode,
        }
