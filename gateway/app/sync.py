import asyncio
import logging
import time
from typing import Any

from app.bus import Bus
from app.cloud_bridge import CloudTarget
from app.dispatcher import Dispatcher
from app.models import ActuatorState, Command, NodeStatus, STATUS_OK
from app.storage import Storage

log = logging.getLogger("sync")

ALLOWED_SHARED_KEYS = ("mode", "temp_high", "temp_low", "hum_high", "hum_low")


def validate_config_value(key: str, raw_value: Any) -> tuple[bool, Any]:
    if key == "mode":
        val = str(raw_value).strip().lower()
        if val in ("auto", "manual"):
            return True, val
        return False, None

    if key in ("temp_high", "temp_low"):
        try:
            val = float(raw_value)
        except (TypeError, ValueError):
            return False, None
        if -40.0 <= val <= 125.0:
            return True, val
        return False, None

    if key in ("hum_high", "hum_low"):
        try:
            val = float(raw_value)
        except (TypeError, ValueError):
            return False, None
        if 0.0 <= val <= 100.0:
            return True, val
        return False, None

    return False, None


async def sync_once(
    target: CloudTarget,
    storage: Storage,
    batch_size: int,
    state: dict[str, Any] | None = None,
) -> int:
    """Đẩy tối đa một lô telemetry lên `target`. Trả về số bản ghi đã đẩy."""
    if not target.connected.is_set():
        return 0

    last = storage.get_cursor(target.name)
    rows = storage.get_after(last, batch_size)
    if not rows:
        return 0

    batch: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        batch.setdefault(r["node_id"], []).append(
            {
                "ts": r["ts"],
                "values": {
                    "temperature": r["temperature"],
                    "humidity": r["humidity"],
                },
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
    q = bus.subscribe("node_status")
    while True:
        try:
            ev: NodeStatus = await q.get()
            for t in targets:
                if ev.online:
                    t.declare_node(ev.node_id)
                else:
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
    q = bus.subscribe("actuator_state")
    while True:
        try:
            ev: ActuatorState = await q.get()
            attr_name = target_names.get(ev.target, f"target_{ev.target}")
            attrs = {attr_name: ev.value}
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

    log.info("[%s] Nhan RPC device=%s id=%s method=%s params=%s", target.name, device, req_id, method, params)

    if method == "setTarget":
        try:
            tgt = int(params["target"])
            val = int(params["value"])
        except (KeyError, TypeError, ValueError):
            target.publish_rpc_response(
                device, int(req_id), {"success": False, "error": "invalid params"}
            )
            return
        cmd = Command(
            node_id=str(device),
            target=tgt,
            value=val,
            source=f"cloud:{target.name}",
        )
        status = await dispatcher.send(cmd)
        target.publish_rpc_response(
            device, int(req_id), {"success": status == STATUS_OK, "status": status}
        )
        return

    if method == "setMode":
        mode_raw = params.get("mode") if isinstance(params, dict) else params
        ok, mode = validate_config_value("mode", mode_raw)
        if not ok:
            target.publish_rpc_response(
                device, int(req_id), {"success": False, "error": "invalid mode"}
            )
            return
        storage.set_config(f"{device}:mode", mode, source=f"cloud:{target.name}")
        target.publish_client_attributes(str(device), {"applied_mode": mode})
        target.publish_rpc_response(
            device, int(req_id), {"success": True, "mode": mode}
        )
        return

    target.publish_rpc_response(
        device, int(req_id), {"success": False, "error": f"unknown method: {method}"}
    )


async def handle_shared_attributes(
    target: CloudTarget,
    payload: dict[str, Any],
    storage: Storage,
) -> None:
    if not target.sync_config:
        return

    device = payload.get("device")
    if not device:
        return

    # v1/gateway/attributes dùng "data", còn attributes/response dùng "values" (hoặc "value")
    attrs = payload.get("data")
    if attrs is None:
        attrs = payload.get("values")
    if not isinstance(attrs, dict):
        return

    applied: dict[str, Any] = {}
    for key, raw_val in attrs.items():
        if key not in ALLOWED_SHARED_KEYS:
            continue
        ok, val = validate_config_value(key, raw_val)
        if not ok:
            log.warning("[%s] Gia tri shared attribute khong hop le %s.%s=%r", target.name, device, key, raw_val)
            continue
        storage.set_config(f"{device}:{key}", val, source=f"cloud:{target.name}")
        applied[f"applied_{key}"] = val
        log.info("[%s] Ap dung cau hinh %s:%s = %s", target.name, device, key, val)

    if applied:
        target.publish_client_attributes(str(device), applied)


async def request_node_configs(target: CloudTarget, node_ids: list[str]) -> None:
    if not target.sync_config:
        return
    keys = list(ALLOWED_SHARED_KEYS)
    for node_id in node_ids:
        target.request_shared_attributes(node_id, keys)
    log.info("[%s] Da yeu cau shared attributes cho %s", target.name, node_ids)
