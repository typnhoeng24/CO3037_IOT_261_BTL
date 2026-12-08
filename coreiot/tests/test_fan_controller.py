"""Unit tests for coreiot.mock_gateway.fan_controller and config."""

from __future__ import annotations

from pathlib import Path

import pytest

from coreiot.mock_gateway.config import load_config
from coreiot.mock_gateway.fan_controller import FanController, NodeState


class TestAutoFanDuty:
    """Verify hysteresis, 5%-step linear interpolation, and clamping."""

    def test_initial_auto_duty_matches_contract_example(self) -> None:
        # Default state: T=30.0, ctrl_t_on=28.0, ctrl_t_max=34.0 -> 66.67% -> 65%
        ctrl = FanController()
        assert ctrl.state.fan_duty == 65

    @pytest.mark.parametrize(
        ("temp", "expected_duty"),
        [
            (20.0, 0),
            (27.0, 0),   # exactly ctrl_t_on - ctrl_hyst -> off
            (28.0, 50),  # exactly ctrl_t_on -> min_duty 50%
            (30.0, 65),  # 50 + (2/6)*50 = 66.67 -> 65%
            (31.0, 75),  # 50 + (3/6)*50 = 75.0 -> 75%
            (34.0, 100), # exactly ctrl_t_max -> 100%
            (40.0, 100), # above ctrl_t_max -> clamped to 100%
        ],
    )
    def test_compute_auto_duty_curve(self, temp: float, expected_duty: int) -> None:
        ctrl = FanController(NodeState(temperature=25.0, fan_duty=0), auto_recompute=False)
        assert ctrl.compute_auto_duty(temp) == expected_duty

    def test_hysteresis_band_preserves_running_or_stopped_state(self) -> None:
        ctrl = FanController(NodeState(temperature=26.0))
        assert ctrl.state.fan_duty == 0

        # Rising into hysteresis band (27.0 < 27.5 < 28.0) while off -> stays 0
        assert ctrl.update_temperature(27.5) == {}
        assert ctrl.state.fan_duty == 0

        # Crossing ctrl_t_on -> turns on at 50%
        assert ctrl.update_temperature(28.0) == {"fan_duty": 50}
        assert ctrl.state.fan_duty == 50

        # Rising further -> 75%
        assert ctrl.update_temperature(31.0) == {"fan_duty": 75}

        # Dropping into hysteresis band while running -> holds at 50%
        assert ctrl.update_temperature(27.5) == {"fan_duty": 50}
        assert ctrl.state.fan_duty == 50

        # Dropping to ctrl_t_on - ctrl_hyst -> turns off
        assert ctrl.update_temperature(27.0) == {"fan_duty": 0}
        assert ctrl.state.fan_duty == 0

        # Rising back into hysteresis band while off -> stays 0
        assert ctrl.update_temperature(27.5) == {}
        assert ctrl.state.fan_duty == 0

    def test_t_max_less_or_equal_t_on_returns_100(self) -> None:
        state = NodeState(temperature=28.0, ctrl_t_on=28.0, ctrl_t_max=28.0)
        ctrl = FanController(state)
        assert ctrl.state.fan_duty == 100


class TestRpcHandling:
    """Verify setTarget and setMode RPC responses and state transitions."""

    def test_set_target_switches_auto_to_manual_and_applies_duty(self) -> None:
        ctrl = FanController(NodeState(temperature=30.0))
        assert ctrl.state.mode == "auto"

        resp = ctrl.handle_rpc("setTarget", {"target": 1, "value": 80})

        assert resp == {
            "success": True,
            "result": "applied",
            "applied_value": 80,
            "state": "ok",
            "mode": "manual",
        }
        assert ctrl.state.mode == "manual"
        assert ctrl.state.fan_duty == 80
        assert ctrl.pop_last_rpc_client_attrs() == {
            "applied_mode": "manual",
            "fan_duty": 80,
        }

        # Temperature change in manual mode must not alter fan_duty
        assert ctrl.update_temperature(40.0) == {}
        assert ctrl.state.fan_duty == 80

    def test_set_mode_to_auto_recalculates_immediately(self) -> None:
        ctrl = FanController(NodeState(temperature=31.0, mode="manual", fan_duty=20), auto_recompute=False)

        resp = ctrl.handle_rpc("setMode", {"mode": "auto"})

        assert resp == {
            "success": True,
            "result": "applied",
            "applied_value": 75,
            "state": "ok",
            "mode": "auto",
        }
        assert ctrl.state.mode == "auto"
        assert ctrl.state.fan_duty == 75
        assert ctrl.pop_last_rpc_client_attrs() == {
            "applied_mode": "auto",
            "fan_duty": 75,
        }

    def test_set_mode_to_manual_keeps_current_duty(self) -> None:
        ctrl = FanController(NodeState(temperature=30.0))
        assert ctrl.state.fan_duty == 65

        resp = ctrl.handle_rpc("setMode", {"mode": "manual"})

        assert resp == {
            "success": True,
            "result": "applied",
            "applied_value": 65,
            "state": "ok",
            "mode": "manual",
        }
        assert ctrl.pop_last_rpc_client_attrs() == {"applied_mode": "manual"}

    @pytest.mark.parametrize(
        ("method", "params", "expected_result"),
        [
            ("setTarget", {"target": 2, "value": 50}, "invalid_target"),
            ("setTarget", {"target": 1, "value": -1}, "invalid_value"),
            ("setTarget", {"target": 1, "value": 101}, "invalid_value"),
            ("setTarget", {"target": 1, "value": True}, "invalid_value"),
            ("setMode", {"mode": "turbo"}, "invalid_mode"),
            ("setMode", {}, "invalid_mode"),
            ("reboot", {}, "unknown_method"),
        ],
    )
    def test_invalid_rpc_rejected_without_mutating_state(
        self,
        method: str,
        params: dict,
        expected_result: str,
    ) -> None:
        ctrl = FanController(NodeState(temperature=30.0))
        before = ctrl.state.to_client_attributes()

        resp = ctrl.handle_rpc(method, params)

        assert resp["success"] is False
        assert resp["result"] == expected_result
        assert ctrl.state.to_client_attributes() == before
        assert ctrl.pop_last_rpc_client_attrs() == {}


class TestAntiLoopSync:
    """Verify cloud <-> local configuration sync prevents feedback loops."""

    def test_update_from_cloud_applies_changed_control_keys_and_ignores_alarms(self) -> None:
        ctrl = FanController(NodeState(temperature=30.0))

        changed = ctrl.update_from_cloud(
            {
                "ctrl_t_on": 29.0,
                "alarm_temp_high": 38.0,
                "alarm_hum_high": 90.0,
                "unknown_key": "ignored",
            }
        )

        # T=30.0 with t_on=29.0, t_max=34.0 -> 50 + (1/5)*50 = 60%
        assert changed == {"applied_ctrl_t_on": 29.0, "fan_duty": 60}
        assert ctrl.state.ctrl_t_on == 29.0
        assert ctrl.state.fan_duty == 60

        # Duplicate push from cloud -> must return empty dict (anti-loop)
        assert ctrl.update_from_cloud({"ctrl_t_on": 29.0}) == {}

    def test_local_change_then_cloud_echo_does_not_loop(self) -> None:
        ctrl = FanController(NodeState(temperature=30.0))

        local_changed = ctrl.update_from_local("ctrl_t_on", 29.0)
        assert local_changed == {"applied_ctrl_t_on": 29.0, "fan_duty": 60}

        # CoreIOT RuleChain writes applied_ctrl_t_on -> Shared Attr ctrl_t_on and pushes it back
        echo_changed = ctrl.update_from_cloud({"ctrl_t_on": 29.0})
        assert echo_changed == {}

    def test_update_from_local_same_value_returns_empty(self) -> None:
        ctrl = FanController(NodeState(temperature=30.0))
        assert ctrl.update_from_local("ctrl_t_on", 28.0) == {}
        assert ctrl.update_from_local("mode", "auto") == {}

    def test_update_from_local_rejects_invalid_keys_and_values(self) -> None:
        ctrl = FanController()
        with pytest.raises(ValueError):
            ctrl.update_from_local("alarm_temp_high", 40.0)
        with pytest.raises(ValueError):
            ctrl.update_from_local("ctrl_hyst", -0.5)
        with pytest.raises(ValueError):
            ctrl.update_from_local("mode", "invalid")


class TestStatusAndFailsafe:
    """Verify online/offline status, failsafe mode, and payload contracts."""

    def test_failsafe_forces_50_and_recovery_recomputes(self) -> None:
        ctrl = FanController(NodeState(temperature=34.0))
        assert ctrl.state.fan_duty == 100

        assert ctrl.set_node_state("failsafe") == {"node_state": "failsafe", "fan_duty": 50}
        assert ctrl.state.fan_duty == 50
        # While failsafe, temperature changes should not override duty
        assert ctrl.update_temperature(20.0) == {}
        assert ctrl.state.fan_duty == 50

        # Recover to ok -> recomputes for T=20.0 -> 0
        assert ctrl.set_node_state("ok") == {"node_state": "ok", "fan_duty": 0}
        assert ctrl.state.fan_duty == 0

    def test_status_and_payload_keys(self) -> None:
        ctrl = FanController(NodeState(temperature=30.0, humidity=65.0))
        assert ctrl.set_status("offline") == {"status": "offline"}
        assert ctrl.set_status("offline") == {}

        assert ctrl.state.to_telemetry_values() == {
            "temperature": 30.0,
            "humidity": 65.0,
            "fan_duty": 65,
        }
        assert set(ctrl.state.to_client_attributes().keys()) == {
            "status",
            "fan_duty",
            "node_state",
            "applied_mode",
            "applied_ctrl_t_on",
            "applied_ctrl_t_max",
            "applied_ctrl_hyst",
        }


def test_load_config_defaults(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("COREIOT_HOST", raising=False)
    monkeypatch.delenv("COREIOT_PORT", raising=False)
    monkeypatch.delenv("COREIOT_TOKEN", raising=False)

    cfg = load_config(env_path=tmp_path / "nonexistent.env")
    assert cfg.host == "app.coreiot.io"
    assert cfg.port == 1883
    assert cfg.gateway_device == "iot-gateway"
    assert cfg.child_device == "node1"
    assert cfg.telemetry_interval_s == 2.0
    assert cfg.heartbeat_interval_s == 10.0
