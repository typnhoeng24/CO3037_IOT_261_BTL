import asyncio
import logging
import math
import time
from typing import Any, Protocol

from app.bus import Bus
from app.cloud_bridge import CloudTarget
from app.dispatcher import Dispatcher
from app.models import ActuatorState, Command, NodeStatus
from app.storage import Storage

log = logging.getLogger("sync")

# Bộ khóa Shared Attributes điều khiển theo team_agreements mục 2.5
ALLOWED_SHARED_KEYS = ("mode", "ctrl_t_on", "ctrl_t_max", "ctrl_hyst")


class ControlSyncHook(Protocol):
    def notify_command_sent(self, node_id: str, target: int, value: int) -> None: ...
    async def sync_node_now(self, node_id: str) -> Any: ...


def validate_config_value(key: str, raw_value: Any) -> tuple[bool, Any]:
    if key == "mode":
        val = str(raw_value).strip().lower()
        if val in ("auto", "manual"):
            return True, val
        return False, None

    if key in ("ctrl_t_on", "ctrl_t_max"):
        try:
            val = float(raw_value)
        except (TypeError, ValueError):
            return False, None
        if math.isfinite(val) and -40.0 <= val <= 60.0:
            return True, round(val, 2)
        return False, None

    if key == "ctrl_hyst":
        try:
            val = float(raw_value)
        except (TypeError, ValueError):
            return False, None
        if math.isfinite(val) and 0.0 <= val <= 20.0:
            return True, round(val, 2)
        return False, None

    return False, None


def _config_equals(key: str, existing_raw: str | None, new_val: Any) -> bool:
    """So sánh giá trị hiện tại trong SQLite với giá trị mới để chống vòng lặp echo (mục 2.6)."""
    if existing_raw is None:
        return False
    if key == "mode":
        return existing_raw.strip().lower() == str(new_val).strip().lower()
    try:
        return math.isclose(float(existing_raw), float(new_val), rel_tol=0.0, abs_tol=1e-6)
    except (TypeError, ValueError):
        return existing_raw == str(new_val)


async def sync_once(
    target: CloudTarget,
    storage: Storage,
    batch_size: int,
    state: dict[str, Any] | None = None,
) -> int:
    """Đẩy tối đa một lô telemetry lên `target` (kèm ts gốc và fan_duty, mục 2.1 & 2.7)."""
    if not target.connected.is_set():
        return 0

    last = storage.get_cursor(target.name)
    rows = storage.get_after(last, batch_size)
    if not rows:
        return 0

    batch: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        values: dict[str, Any] = {
            "temperature": r["temperature"],
            "humidity": r["humidity"],
        }
        if r.get("applied_value") is not None:
            values["fan_duty"] = int(r["applied_value"])
        batch.setdefault(r["node_id"], []).append(
            {
                "ts": r["ts"],
                "values": values,
            }
        )

    ok = await asyncio.to_thread(target.publish_telemetry, batch)
    if ok:
        storage.set_cursor(target.name, rows[-1]["id"])
        if state is not None:
            state["last_sync_ts"] = int(time.time() * 1000)
        log.debug(
            "[%s] Da dong bo %d ban ghi (cursor -> %d)",
            target.name, len(rows), rows[-1]["id"],
        )
        return len(rows)
    return 0


async def sync_loop(
    target: CloudTarget,
    storage: Storage,
    sync_cfg: dict[str, Any],
    state: dict[str, Any],
) -> None:
    batch_size = int(sync_cfg.get("batch_size", 200))
    idle_sleep_s = float(sync_cfg.get("idle_sleep_s", 1.0))

    while True:
        try:
            if not target.connected.is_set():
                await asyncio.sleep(2.0)
                continue
            sent = await sync_once(target, storage, batch_size, state=state)
            if sent == 0:
                await asyncio.sleep(idle_sleep_s)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("[%s] Loi trong sync_loop", target.name)
            await asyncio.sleep(2.0)


async def heartbeat_loop(
    target: CloudTarget,
    storage: Storage,
    sync_cfg: dict[str, Any],
    start_time: float,
    state: dict[str, Any],
) -> None:
    """Đẩy trạng thái gateway dạng Telemetry mỗi 10 s (mục 2.8)."""
    heartbeat_s = float(sync_cfg.get("heartbeat_s", 10))
    while True:
        try:
            if target.connected.is_set():
                payload = {
                    "nodes_online": storage.count_online_nodes(),
                    "uptime_s": int(time.monotonic() - start_time),
                    "queue_size": storage.get_queue_size(target.name),
                    "last_sync_ts": int(state.get("last_sync_ts", 0)),
                }
                target.publish_gateway_telemetry(payload)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("[%s] Loi trong heartbeat_loop", target.name)
        await asyncio.sleep(heartbeat_s)


async def retention_loop(
    storage: Storage,
    target_names: list[str],
    retention_days: int,
    interval_s: float = 3600.0,
) -> None:
    if retention_days <= 0 or not target_names:
        return
    while True:
        try:
            deleted = storage.prune_synced_telemetry(retention_days, target_names)
            if deleted > 0:
                log.info("Da don %d ban ghi telemetry cu hon %d ngay", deleted, retention_days)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("Loi trong retention_loop")
        await asyncio.sleep(interval_s)


async def node_status_loop(bus: Bus, targets: list[CloudTarget]) -> None:
    """Báo node online/offline qua cả connect/disconnect lẫn Client Attribute `status` (mục 2.8)."""
    q = bus.subscribe("node_status")
    while True:
        try:
            ev: NodeStatus = await q.get()
            for t in targets:
                if ev.online:
                    t.declare_node(ev.node_id)
                    t.publish_client_attributes(ev.node_id, {"status": "online"})
                else:
                    t.publish_client_attributes(ev.node_id, {"status": "offline"})
                    t.disconnect_node(ev.node_id)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("Loi trong node_status_loop")


async def actuator_state_loop(
    bus: Bus,
    targets: list[CloudTarget],
    target_names: dict[int, str],
) -> None:
    """Đẩy Client Attributes `fan_duty` và `node_state` khi có thay đổi (mục 2.9)."""
    q = bus.subscribe("actuator_state")
    while True:
        try:
            ev: ActuatorState = await q.get()
            attr_name = target_names.get(ev.target, f"target_{ev.target}")
            attrs = {attr_name: ev.value, "node_state": ev.state}
            for t in targets:
                t.publish_client_attributes(ev.node_id, attrs)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("Loi trong actuator_state_loop")


async def handle_rpc(
    target: CloudTarget,
    payload: dict[str, Any],
    dispatcher: Dispatcher,
    storage: Storage,
    control_engine: ControlSyncHook | None = None,
    sync_targets: list[CloudTarget] | None = None,
) -> None:
    device = payload.get("device")
    data = payload.get("data")
    if not device or not isinstance(data, dict):
        log.warning("[%s] RPC khong hop le: %s", target.name, payload)
        return

    req_id = data.get("id")
    method = data.get("method")
    params = data.get("params") or {}
    if req_id is None or not method:
        log.warning("[%s] RPC thieu id/method: %s", target.name, payload)
        return

    node_id = str(device)
    log.info(
        "[%s] Nhan RPC device=%s id=%s method=%s params=%s",
        target.name, node_id, req_id, method, params,
    )

    if method == "setTarget":
        try:
            tgt = int(params["target"])
            val = int(params["value"])
        except (KeyError, TypeError, ValueError):
            target.publish_rpc_response(
                node_id, int(req_id), {"success": False, "error": "invalid params"}
            )
            return

        if tgt <= 0 or not (0 <= val <= 100):
            target.publish_rpc_response(
                node_id,
                int(req_id),
                {"success": False, "result": "invalid", "error": "value must be 0..100"},
            )
            return

        # Mục 2.4: gọi setTarget khi đang ở auto -> tự chuyển sang manual và lưu setpoint
        prev_mode = dispatcher.cfg_mode(node_id)
        if prev_mode != "manual":
            storage.set_config(f"{node_id}:mode", "manual", source=f"cloud:{target.name}")
            _publish_applied_attrs(
                node_id, {"applied_mode": "manual"}, target, sync_targets
            )
        storage.set_config(
            f"{node_id}:manual_target_{tgt}", val, source=f"cloud:{target.name}"
        )

        if control_engine is not None:
            control_engine.notify_command_sent(node_id, tgt, val)

        cmd = Command(
            node_id=node_id,
            target=tgt,
            value=val,
            source=f"cloud:{target.name}",
            wait_ack=True,
        )
        res = await dispatcher.send(cmd)
        target.publish_rpc_response(
            node_id,
            int(req_id),
            {
                "success": res.success,
                "result": res.result,
                "applied_value": res.applied_value,
                "state": res.state,
                "mode": "manual",
            },
        )
        return

    if method == "setMode":
        mode_raw = params.get("mode") if isinstance(params, dict) else params
        ok, mode = validate_config_value("mode", mode_raw)
        if not ok:
            target.publish_rpc_response(
                node_id, int(req_id), {"success": False, "error": "invalid mode"}
            )
            return

        prev_raw = storage.get_config(f"{node_id}:mode")
        storage.set_config(f"{node_id}:mode", mode, source=f"cloud:{target.name}")
        if not _config_equals("mode", prev_raw, mode):
            _publish_applied_attrs(
                node_id, {"applied_mode": mode}, target, sync_targets
            )

        if mode == "auto" and control_engine is not None:
            await control_engine.sync_node_now(node_id)

        target.publish_rpc_response(
            node_id, int(req_id), {"success": True, "mode": mode}
        )
        return

    target.publish_rpc_response(
        node_id, int(req_id), {"success": False, "error": f"unknown method: {method}"}
    )


def _publish_applied_attrs(
    node_id: str,
    attrs: dict[str, Any],
    origin: CloudTarget,
    sync_targets: list[CloudTarget] | None,
) -> None:
    if not attrs:
        return
    if sync_targets is not None:
        sent_origin = False
        for t in sync_targets:
            if t.sync_config:
                t.publish_client_attributes(node_id, attrs)
                if t is origin:
                    sent_origin = True
        if not sent_origin and origin.sync_config:
            origin.publish_client_attributes(node_id, attrs)
    elif origin.sync_config:
        origin.publish_client_attributes(node_id, attrs)


async def handle_shared_attributes(
    target: CloudTarget,
    payload: dict[str, Any],
    storage: Storage,
    control_engine: ControlSyncHook | None = None,
) -> None:
    if not target.sync_config:
        return

    device = payload.get("device")
    if not device:
        return
    node_id = str(device)

    # v1/gateway/attributes dùng "data", còn attributes/response dùng "values"
    attrs = payload.get("data")
    if attrs is None:
        attrs = payload.get("values")
    if not isinstance(attrs, dict):
        return

    applied: dict[str, Any] = {}
    need_resync = False
    for key, raw_val in attrs.items():
        if key not in ALLOWED_SHARED_KEYS:
            continue
        ok, val = validate_config_value(key, raw_val)
        if not ok:
            log.warning(
                "[%s] Gia tri shared attribute khong hop le %s.%s=%r",
                target.name, node_id, key, raw_val,
            )
            continue

        # Chống vòng lặp echo (mục 2.6): nếu trùng giá trị hiện tại trong SQLite thì bỏ qua
        existing = storage.get_config(f"{node_id}:{key}")
        if _config_equals(key, existing, val):
            log.debug(
                "[%s] Bo qua echo shared attribute %s:%s = %s",
                target.name, node_id, key, val,
            )
            continue

        storage.set_config(f"{node_id}:{key}", val, source=f"cloud:{target.name}")
        applied[f"applied_{key}"] = val
        if key.startswith("ctrl_") or (key == "mode" and val == "auto"):
            need_resync = True
        log.info("[%s] Ap dung cau hinh %s:%s = %s", target.name, node_id, key, val)

    if applied:
        target.publish_client_attributes(node_id, applied)
    if need_resync and control_engine is not None:
        await control_engine.sync_node_now(node_id)


async def request_node_configs(target: CloudTarget, node_ids: list[str]) -> None:
    if not target.sync_config:
        return
    keys = list(ALLOWED_SHARED_KEYS)
    for node_id in node_ids:
        target.request_shared_attributes(node_id, keys)
    log.info("[%s] Da yeu cau shared attributes cho %s", target.name, node_ids)
