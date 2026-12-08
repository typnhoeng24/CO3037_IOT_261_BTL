"""Unit tests mirroring the 4 CoreIOT RuleChain TBEL scripts (T12).

Each helper function below is a 1-to-1 Python port of the corresponding script
in ``coreiot/scripts/`` so boundary conditions can be verified automatically
with pytest.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parents[1] / "scripts"
MAX_REALTIME_DELAY_MS = 120_000
APPLIED_TO_SHARED_MAP: dict[str, str] = {
    "applied_mode": "mode",
    "applied_ctrl_t_on": "ctrl_t_on",
    "applied_ctrl_t_max": "ctrl_t_max",
    "applied_ctrl_hyst": "ctrl_hyst",
}


# ---------------------------------------------------------------------------
# Reference Python mirrors of the 4 TBEL scripts
# ---------------------------------------------------------------------------


def _parse_float(value: Any) -> float | None:
    """Mirror TBEL parseFloat + !Double.isNaN check."""
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    if math.isnan(parsed) or math.isinf(parsed):
        return None
    return parsed


def _parse_long(value: Any) -> int | None:
    """Mirror TBEL parseLong on int or numeric string."""
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def tbel_heat_index(msg: dict[str, Any] | None) -> dict[str, Any] | None:
    """Mirror ``coreiot/scripts/tbel_heat_index.tbel``."""
    if msg is None:
        return None
    out = dict(msg)
    if "temperature" not in out or "humidity" not in out:
        return out

    t = _parse_float(out.get("temperature"))
    rh = _parse_float(out.get("humidity"))
    if t is None or rh is None:
        return out

    if t < 27.0 or rh < 40.0:
        out["heat_index"] = round(t, 2)
        return out

    tf = t * 9.0 / 5.0 + 32.0
    hi_f = (
        -42.379
        + 2.04901523 * tf
        + 10.14333127 * rh
        - 0.22475541 * tf * rh
        - 0.00683783 * tf * tf
        - 0.05481717 * rh * rh
        + 0.00122874 * tf * tf * rh
        + 0.00085282 * tf * rh * rh
        - 0.00000199 * tf * tf * rh * rh
    )

    if rh < 13.0 and 80.0 <= tf <= 112.0:
        hi_f -= ((13.0 - rh) / 4.0) * math.sqrt((17.0 - abs(tf - 95.0)) / 17.0)
    elif rh > 85.0 and 80.0 <= tf <= 87.0:
        hi_f += ((rh - 85.0) / 10.0) * ((87.0 - tf) / 5.0)

    hi_c = (hi_f - 32.0) * 5.0 / 9.0
    out["heat_index"] = round(hi_c, 2)
    return out


def tbel_filter_realtime(metadata: dict[str, Any] | None, now_ms: int) -> bool:
    """Mirror ``coreiot/scripts/tbel_filter_realtime.tbel``."""
    if metadata is None or metadata.get("ts") is None:
        return True
    msg_ts = _parse_long(metadata.get("ts"))
    if msg_ts is None:
        return True
    return (now_ms - msg_ts) <= MAX_REALTIME_DELAY_MS


def tbel_filter_applied_sync(msg: dict[str, Any] | None) -> bool:
    """Mirror ``coreiot/scripts/tbel_filter_applied_sync.tbel``."""
    if msg is None:
        return False
    return any(msg.get(key) is not None for key in APPLIED_TO_SHARED_MAP)


def tbel_map_applied_to_shared(msg: dict[str, Any] | None) -> dict[str, Any]:
    """Mirror ``coreiot/scripts/tbel_map_applied_to_shared.tbel``."""
    new_msg: dict[str, Any] = {}
    if msg is None:
        return new_msg
    for applied_key, shared_key in APPLIED_TO_SHARED_MAP.items():
        if msg.get(applied_key) is not None:
            new_msg[shared_key] = msg[applied_key]
    return new_msg


# ---------------------------------------------------------------------------
# 1. Heat Index Transformation Tests
# ---------------------------------------------------------------------------


class TestHeatIndex:
    """Verify NOAA Rothfusz heat_index calculation and guard rails."""

    @pytest.mark.parametrize(
        ("temp", "hum", "expected"),
        [
            (20.0, 60.0, 20.0),
            (26.9, 80.0, 26.9),
            (26.994, 90.0, 26.99),
            (35.0, 39.9, 35.0),
            (32.5, 25.0, 32.5),
        ],
    )
    def test_cool_or_dry_returns_rounded_temperature(
        self, temp: float, hum: float, expected: float
    ) -> None:
        result = tbel_heat_index({"temperature": temp, "humidity": hum, "fan_duty": 50})
        assert result is not None
        assert result["heat_index"] == expected
        assert result["fan_duty"] == 50

    def test_exact_threshold_27c_40pct_uses_rothfusz(self) -> None:
        result = tbel_heat_index({"temperature": 27.0, "humidity": 40.0})
        assert result is not None
        # At 27°C (80.6°F) and 40% RH, NOAA Rothfusz gives 80.35°F (26.86°C)
        assert result["heat_index"] == pytest.approx(26.86, abs=0.01)

    def test_hot_and_humid_38c_80pct_produces_high_heat_index(self) -> None:
        result = tbel_heat_index({"temperature": 38.0, "humidity": 80.0})
        assert result is not None
        # NOAA Rothfusz at 38°C (100.4°F), 80% RH -> 160.31°F (71.28°C)
        assert result["heat_index"] == pytest.approx(71.28, abs=0.01)
        assert result["heat_index"] > 38.0

    def test_high_humidity_adjustment_band_above_85pct(self) -> None:
        # 28.5°C = 83.3°F (within 80..87°F) and RH = 90% (> 85%) triggers positive adjustment
        t, rh = 28.5, 90.0
        tf = t * 9.0 / 5.0 + 32.0
        base_hi_f = (
            -42.379
            + 2.04901523 * tf
            + 10.14333127 * rh
            - 0.22475541 * tf * rh
            - 0.00683783 * tf * tf
            - 0.05481717 * rh * rh
            + 0.00122874 * tf * tf * rh
            + 0.00085282 * tf * rh * rh
            - 0.00000199 * tf * tf * rh * rh
        )
        expected_adj_f = ((rh - 85.0) / 10.0) * ((87.0 - tf) / 5.0)
        expected_c = round((base_hi_f + expected_adj_f - 32.0) * 5.0 / 9.0, 2)

        result = tbel_heat_index({"temperature": t, "humidity": rh})
        assert result is not None
        assert result["heat_index"] == expected_c

    def test_string_numeric_inputs_are_parsed(self) -> None:
        result = tbel_heat_index({"temperature": "30.0", "humidity": "65.0"})
        assert result is not None
        assert "heat_index" in result
        assert result["heat_index"] > 30.0

    @pytest.mark.parametrize(
        "payload",
        [
            {"humidity": 65.0},
            {"temperature": 30.0},
            {"temperature": None, "humidity": 65.0},
            {"temperature": 30.0, "humidity": None},
            {"temperature": "bad", "humidity": 65.0},
            {"fan_duty": 65},
            {},
        ],
    )
    def test_missing_or_invalid_fields_skipped_safely(
        self, payload: dict[str, Any]
    ) -> None:
        result = tbel_heat_index(payload)
        assert result == payload
        assert "heat_index" not in result

    def test_none_msg_returns_none(self) -> None:
        assert tbel_heat_index(None) is None


# ---------------------------------------------------------------------------
# 2. Realtime Filter Tests (now - ts <= 120000 ms)
# ---------------------------------------------------------------------------


class TestFilterRealtime:
    """Verify backfill filtering at the 120-second boundary."""

    NOW_MS = 1_733_580_000_000

    def test_current_timestamp_passes(self) -> None:
        assert tbel_filter_realtime({"ts": self.NOW_MS}, self.NOW_MS) is True

    def test_119_seconds_old_passes(self) -> None:
        ts_119s = self.NOW_MS - 119_000
        assert tbel_filter_realtime({"ts": ts_119s}, self.NOW_MS) is True
        assert tbel_filter_realtime({"ts": str(ts_119s)}, self.NOW_MS) is True

    def test_exact_120_seconds_boundary_passes(self) -> None:
        ts_120s = self.NOW_MS - 120_000
        assert tbel_filter_realtime({"ts": ts_120s}, self.NOW_MS) is True
        assert tbel_filter_realtime({"ts": str(ts_120s)}, self.NOW_MS) is True

    def test_121_seconds_old_is_blocked(self) -> None:
        ts_121s = self.NOW_MS - 121_000
        assert tbel_filter_realtime({"ts": ts_121s}, self.NOW_MS) is False
        assert tbel_filter_realtime({"ts": str(ts_121s)}, self.NOW_MS) is False

    def test_5_minutes_backfill_is_blocked(self) -> None:
        ts_5m = self.NOW_MS - 5 * 60 * 1000
        assert tbel_filter_realtime({"ts": str(ts_5m)}, self.NOW_MS) is False

    def test_slight_future_clock_skew_passes(self) -> None:
        ts_future = self.NOW_MS + 5_000
        assert tbel_filter_realtime({"ts": ts_future}, self.NOW_MS) is True

    @pytest.mark.parametrize(
        "metadata",
        [None, {}, {"ts": None}, {"ts": "not-a-timestamp"}],
    )
    def test_missing_or_unparseable_ts_fails_open(
        self, metadata: dict[str, Any] | None
    ) -> None:
        assert tbel_filter_realtime(metadata, self.NOW_MS) is True


# ---------------------------------------------------------------------------
# 3. Applied Sync Filter Tests
# ---------------------------------------------------------------------------


class TestFilterAppliedSync:
    """Verify Client Attribute filter for applied_* reverse-sync keys."""

    @pytest.mark.parametrize(
        ("key", "value"),
        [
            ("applied_mode", "manual"),
            ("applied_ctrl_t_on", 29.0),
            ("applied_ctrl_t_max", 35.0),
            ("applied_ctrl_hyst", 1.5),
        ],
    )
    def test_each_applied_key_passes(self, key: str, value: Any) -> None:
        assert tbel_filter_applied_sync({key: value}) is True

    def test_mixed_payload_with_fan_duty_and_applied_key_passes(self) -> None:
        msg = {
            "fan_duty": 70,
            "node_state": "ok",
            "status": "online",
            "applied_ctrl_t_on": 29.5,
        }
        assert tbel_filter_applied_sync(msg) is True

    @pytest.mark.parametrize(
        "msg",
        [
            None,
            {},
            {"fan_duty": 65, "node_state": "ok", "status": "online"},
            {"applied_mode": None, "applied_ctrl_t_on": None},
            {"applied_fan_duty": 80},
            {"mode": "auto", "ctrl_t_on": 28.0},
        ],
    )
    def test_payload_without_valid_applied_keys_is_blocked(
        self, msg: dict[str, Any] | None
    ) -> None:
        assert tbel_filter_applied_sync(msg) is False


# ---------------------------------------------------------------------------
# 4. Map Applied -> Shared Attributes Transformation Tests
# ---------------------------------------------------------------------------


class TestMapAppliedToShared:
    """Verify prefix stripping and strict whitelisting of shared attributes."""

    def test_maps_all_four_applied_keys(self) -> None:
        msg = {
            "applied_mode": "auto",
            "applied_ctrl_t_on": 28.5,
            "applied_ctrl_t_max": 35.0,
            "applied_ctrl_hyst": 1.5,
        }
        assert tbel_map_applied_to_shared(msg) == {
            "mode": "auto",
            "ctrl_t_on": 28.5,
            "ctrl_t_max": 35.0,
            "ctrl_hyst": 1.5,
        }

    def test_strips_non_whitelisted_client_attributes(self) -> None:
        original = {
            "fan_duty": 80,
            "node_state": "ok",
            "status": "online",
            "applied_ctrl_t_on": 29.0,
            "applied_unknown": 123,
        }
        snapshot = dict(original)

        mapped = tbel_map_applied_to_shared(original)

        assert mapped == {"ctrl_t_on": 29.0}
        assert "fan_duty" not in mapped
        assert "node_state" not in mapped
        assert "status" not in mapped
        assert original == snapshot

    def test_payload_without_applied_keys_produces_empty_dict(self) -> None:
        assert tbel_map_applied_to_shared({"fan_duty": 50, "status": "online"}) == {}
        assert tbel_map_applied_to_shared({}) == {}
        assert tbel_map_applied_to_shared(None) == {}

    def test_ignores_applied_keys_with_none_value(self) -> None:
        msg = {"applied_mode": None, "applied_ctrl_hyst": 2.0}
        assert tbel_map_applied_to_shared(msg) == {"ctrl_hyst": 2.0}


# ---------------------------------------------------------------------------
# 5. Deliverable Script Files Sanity Checks
# ---------------------------------------------------------------------------


class TestScriptArtifacts:
    """Ensure the 4 TBEL files and widget RPC guide exist with required keys."""

    @pytest.mark.parametrize(
        ("filename", "required_tokens"),
        [
            (
                "tbel_heat_index.tbel",
                ["msg.heat_index", "msg.temperature", "msg.humidity", "-42.379", "return {msg: msg"],
            ),
            (
                "tbel_filter_realtime.tbel",
                ["120000", "metadata.ts", "Date.now()"],
            ),
            (
                "tbel_filter_applied_sync.tbel",
                ["applied_mode", "applied_ctrl_t_on", "applied_ctrl_t_max", "applied_ctrl_hyst"],
            ),
            (
                "tbel_map_applied_to_shared.tbel",
                [
                    "newMsg.mode",
                    "newMsg.ctrl_t_on",
                    "newMsg.ctrl_t_max",
                    "newMsg.ctrl_hyst",
                    "return {msg: newMsg",
                ],
            ),
            (
                "widget_rpc_snippets.md",
                ["setTarget", "setMode", '"target": 1', '"mode": "auto"', '"mode": "manual"'],
            ),
        ],
    )
    def test_script_file_contains_expected_contract_tokens(
        self, filename: str, required_tokens: list[str]
    ) -> None:
        path = SCRIPTS_DIR / filename
        assert path.is_file(), f"Missing deliverable: {path}"
        content = path.read_text(encoding="utf-8")
        for token in required_tokens:
            assert token in content, f"Token {token!r} missing from {filename}"
