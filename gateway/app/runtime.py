import asyncio
import logging
import time
from pathlib import Path
from typing import Any

from app.bus import Bus
from app.cloud_bridge import CloudTarget
from app.config import save_config
from app.control_engine import ControlEngine
from app.dispatcher import Dispatcher
from app.models import Command
from app.mqtt_local import DEFAULT_OFFLINE_AFTER_S, MqttLocal
from app.storage import Storage
from app.sync import (
    ALLOWED_SHARED_KEYS,
    actuator_state_loop,
    handle_rpc,
    handle_shared_attributes,
    heartbeat_loop,
    node_status_loop,
    request_node_configs,
    retention_loop,
    sync_loop,
    validate_config_value,
)

log = logging.getLogger("runtime")


def is_placeholder(value: Any) -> bool:
    if value is None:
        return True
    text = str(value).strip()
    return text == "" or text.upper() == "CHANGE_ME"


def mask_secret(value: Any) -> str:
    if is_placeholder(value):
        return ""
    s = str(value)
    if len(s) <= 4:
        return "****"
    return "****" + s[-4:]


def build_target_names(cfg: dict[str, Any]) -> dict[int, str]:
    raw = cfg.get("targets") or {1: "fan_duty"}
    out: dict[int, str] = {}
    for k, v in raw.items():
        try:
            tid = int(k)
        except (TypeError, ValueError):
            continue
        if isinstance(v, dict):
            out[tid] = str(v.get("name") or f"target_{tid}")
        else:
            out[tid] = str(v)
    return out


class GatewayRuntime:
    """Quản lý toàn bộ thành phần chạy của gateway và cho phép web local thao tác trực tiếp."""

    def __init__(
        self,
        cfg: dict[str, Any],
        save_path: Path,
        loop: asyncio.AbstractEventLoop,
        connect_brokers: bool = True,
    ) -> None:
        self.cfg = cfg
        self.save_path = save_path
        self.loop = loop
        self.connect_brokers = connect_brokers
        self.start_time = time.monotonic()

        db_path = cfg.get("storage", {}).get("db_path", "data/gateway.db")
        self.storage = Storage(db_path)
        self.bus = Bus()

        self.target_names = build_target_names(cfg)
        self.primary_target = int(cfg.get("control", {}).get("primary_target", 1))
        self.mqtt_local = MqttLocal(
            cfg=cfg.get("mqtt_local", {}),
            storage=self.storage,
            bus=self.bus,
            loop=loop,
            nodes_cfg=cfg.get("nodes", []),
            primary_target=self.primary_target,
        )
        self.dispatcher = Dispatcher(
            cfg=cfg, storage=self.storage, bus=self.bus, mqtt=self.mqtt_local
        )
        self.control_engine = ControlEngine(
            cfg=cfg, storage=self.storage, bus=self.bus, dispatcher=self.dispatcher
        )

        # Danh sách mutable để node_status_loop & actuator_state_loop luôn thấy các cloud mới nhất
        self.cloud_targets: list[CloudTarget] = []
        self._cloud_by_name: dict[str, CloudTarget] = {}
        self._cloud_states: dict[str, dict[str, Any]] = {}
        self._cloud_tasks: dict[str, list[asyncio.Task[Any]]] = {}
        self._core_tasks: list[asyncio.Task[Any]] = []
        self._started = False

    def _node_ids(self) -> list[str]:
        return [str(n["node_id"]) for n in self.cfg.get("nodes", [])]

    async def _on_rpc(self, t: CloudTarget, payload: dict[str, Any]) -> None:
        await handle_rpc(
            t,
            payload,
            self.dispatcher,
            self.storage,
            control_engine=self.control_engine,
            sync_targets=self.cloud_targets,
        )

    async def _on_attrs(self, t: CloudTarget, payload: dict[str, Any]) -> None:
        await handle_shared_attributes(
            t, payload, self.storage, control_engine=self.control_engine
        )

    async def _on_connected(self, t: CloudTarget) -> None:
        if t.sync_config:
            await request_node_configs(t, self._node_ids())

    def _on_cloud_status_change(self, t: CloudTarget, connected: bool) -> None:
        self.bus.publish(
            "connection_status",
            {"source": f"cloud:{t.name}", "connected": connected},
        )

    def _start_cloud_from_cfg(self, c_cfg: dict[str, Any]) -> None:
        name = str(c_cfg["name"])
        if not c_cfg.get("enabled", True):
            log.info("[%s] Cloud bi tat (enabled=false), bo qua", name)
            return
        if is_placeholder(c_cfg.get("host")) or is_placeholder(c_cfg.get("token")):
            log.warning(
                "[%s] Chua cau hinh host/token (con CHANGE_ME), bo qua ket noi cloud nay",
                name,
            )
            return

        self.storage.ensure_cursor(name)
        target = CloudTarget(
            name=name,
            host=str(c_cfg["host"]),
            port=int(c_cfg.get("port", 1883)),
            token=str(c_cfg["token"]),
            tls=bool(c_cfg.get("tls", False)),
            sync_config=bool(c_cfg.get("sync_config", False)),
            loop=self.loop,
            on_rpc=self._on_rpc,
            on_shared_attributes=self._on_attrs,
            on_connected=self._on_connected,
            on_status_change=self._on_cloud_status_change,
            keepalive=c_cfg.get("keepalive"),
        )
        for nid in self._node_ids():
            target.declare_node(nid)

        state = self._cloud_states.setdefault(name, {"last_sync_ts": 0})
        self.cloud_targets.append(target)
        self._cloud_by_name[name] = target

        if self.connect_brokers:
            target.start()

        sync_cfg = self.cfg.get("sync", {})
        self._cloud_tasks[name] = [
            asyncio.create_task(
                sync_loop(target, self.storage, sync_cfg, state),
                name=f"sync:{name}",
            ),
            asyncio.create_task(
                heartbeat_loop(target, self.storage, sync_cfg, self.start_time, state),
                name=f"heartbeat:{name}",
            ),
        ]

    async def _stop_cloud(self, name: str) -> None:
        tasks = self._cloud_tasks.pop(name, [])
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

        target = self._cloud_by_name.pop(name, None)
        if target is not None:
            if target in self.cloud_targets:
                self.cloud_targets.remove(target)
            if self.connect_brokers:
                target.stop()

    def start(self) -> None:
        if self._started:
            return
        self._started = True

        if self.connect_brokers:
            self.mqtt_local.start()

        for c_cfg in self.cfg.get("clouds", []):
            self._start_cloud_from_cfg(c_cfg)

        self._core_tasks = [
            asyncio.create_task(
                self.mqtt_local.offline_watchdog_loop(), name="offline_watchdog"
            ),
            asyncio.create_task(
                self.dispatcher.run_ack_listener(), name="ack_listener"
            ),
            asyncio.create_task(self.control_engine.run(), name="control_engine"),
            asyncio.create_task(
                node_status_loop(self.bus, self.cloud_targets), name="node_status"
            ),
            asyncio.create_task(
                actuator_state_loop(self.bus, self.cloud_targets, self.target_names),
                name="actuator_state",
            ),
        ]

        retention_days = int(self.cfg.get("sync", {}).get("retention_days", 0))
        if retention_days > 0:
            all_names = [str(c["name"]) for c in self.cfg.get("clouds", [])]
            self._core_tasks.append(
                asyncio.create_task(
                    retention_loop(self.storage, all_names, retention_days),
                    name="retention",
                )
            )

    async def stop(self) -> None:
        for name in list(self._cloud_by_name.keys()):
            await self._stop_cloud(name)
        for t in self._core_tasks:
            t.cancel()
        if self._core_tasks:
            await asyncio.gather(*self._core_tasks, return_exceptions=True)
        self._core_tasks.clear()
        if self.connect_brokers:
            self.mqtt_local.stop()
        self.storage.close()

    # --- API actions ---

    def get_snapshot(self) -> dict[str, Any]:
        defaults = self.cfg.get("defaults", {})
        mqtt_cfg = self.cfg.get("mqtt_local", {})
        ctrl_cfg = self.cfg.get("control", {})

        node_cfg_map = {
            str(n["node_id"]): float(n.get("offline_after_s", DEFAULT_OFFLINE_AFTER_S))
            for n in self.cfg.get("nodes", [])
        }
        db_devices = {d["node_id"]: d for d in self.storage.list_devices()}
        all_node_ids = list(
            dict.fromkeys(list(node_cfg_map.keys()) + list(db_devices.keys()))
        )

        nodes_out: list[dict[str, Any]] = []
        for nid in all_node_ids:
            dev = db_devices.get(nid)
            latest = self.storage.get_latest_telemetry(nid)
            states = self.storage.get_node_states(nid)
            nodes_out.append(
                {
                    "node_id": nid,
                    "configured": nid in node_cfg_map,
                    "offline_after_s": node_cfg_map.get(nid, DEFAULT_OFFLINE_AFTER_S),
                    "online": bool(dev["online"]) if dev else False,
                    "node_state": dev["node_state"] if dev else None,
                    "last_seen": dev["last_seen"] if dev else None,
                    "last_reading_id": dev["last_reading_id"] if dev else None,
                    "lost_total": int(dev["lost_total"] or 0) if dev else 0,
                    "telemetry": latest,
                    "mode": str(self.storage.get_cfg(nid, "mode", defaults) or "auto"),
                    "thresholds": {
                        "ctrl_t_on": self.storage.get_cfg(nid, "ctrl_t_on", defaults),
                        "ctrl_t_max": self.storage.get_cfg(nid, "ctrl_t_max", defaults),
                        "ctrl_hyst": self.storage.get_cfg(nid, "ctrl_hyst", defaults),
                    },
                    "states": states,
                }
            )

        clouds_out: list[dict[str, Any]] = []
        for c_cfg in self.cfg.get("clouds", []):
            name = str(c_cfg["name"])
            active = self._cloud_by_name.get(name)
            st = self._cloud_states.get(name, {})
            clouds_out.append(
                {
                    "name": name,
                    "enabled": bool(c_cfg.get("enabled", True)),
                    "host": str(c_cfg.get("host", "")),
                    "port": int(c_cfg.get("port", 1883)),
                    "tls": bool(c_cfg.get("tls", False)),
                    "sync_config": bool(c_cfg.get("sync_config", False)),
                    "has_token": not is_placeholder(c_cfg.get("token")),
                    "token_masked": mask_secret(c_cfg.get("token")),
                    "connected": bool(active and active.connected.is_set()),
                    "queue_size": self.storage.get_queue_size(name),
                    "last_sync_ts": int(st.get("last_sync_ts", 0)),
                }
            )

        return {
            "uptime_s": int(time.monotonic() - self.start_time),
            "mqtt_local": {
                "host": str(mqtt_cfg.get("host", "127.0.0.1")),
                "port": int(mqtt_cfg.get("port", 1883)),
                "username": str(mqtt_cfg.get("username", "")),
                "has_password": not is_placeholder(mqtt_cfg.get("password")),
                "connected": bool(self.mqtt_local._connected),
            },
            "clouds": clouds_out,
            "nodes": nodes_out,
            "targets": {str(k): v for k, v in self.target_names.items()},
            "control": {
                "lease_interval_s": float(ctrl_cfg.get("lease_interval_s", 2.0)),
                "ttl_s": int(ctrl_cfg.get("ttl_s", 6)),
                "min_duty": int(ctrl_cfg.get("min_duty", 50)),
                "duty_step": int(ctrl_cfg.get("duty_step", 5)),
                "primary_target": self.primary_target,
            },
            "commands": self.storage.get_recent_commands(limit=25),
        }

    async def send_manual_command(
        self, node_id: str, target: int, value: int
    ) -> dict[str, Any]:
        tgt = int(target)
        val = int(value)
        if tgt <= 0:
            raise ValueError("target phai la so nguyen duong")
        if not (0 <= val <= 100):
            raise ValueError("value phai nam trong khoang 0..100 (%)")

        # Chuyển sang manual nếu đang ở auto (nhất quán với RPC setTarget mục 2.4)
        prev_mode = self.dispatcher.cfg_mode(node_id)
        if prev_mode != "manual":
            self.storage.set_config(f"{node_id}:mode", "manual", source="web_local")
            for t in self.cloud_targets:
                if t.sync_config:
                    t.publish_client_attributes(node_id, {"applied_mode": "manual"})

        self.storage.set_config(f"{node_id}:manual_target_{tgt}", val, source="web_local")
        self.control_engine.notify_command_sent(node_id, tgt, val)

        cmd = Command(
            node_id=node_id,
            target=tgt,
            value=val,
            source="manual",
            ttl_s=self.control_engine.ttl_s,
            wait_ack=True,
        )
        res = await self.dispatcher.send(cmd)
        return {
            "success": res.success,
            "result": res.result,
            "cmd_id": res.cmd_id,
            "applied_value": res.applied_value,
            "state": res.state,
            "mode": "manual",
            "retries": res.retries,
            "latency_ms": res.latency_ms,
        }

    def update_node_config(self, node_id: str, updates: dict[str, Any]) -> dict[str, Any]:
        defaults = self.cfg.get("defaults", {})
        applied: dict[str, Any] = {}
        invalid: list[str] = []

        for key, raw_val in updates.items():
            if key not in ALLOWED_SHARED_KEYS or raw_val is None:
                continue
            ok, val = validate_config_value(key, raw_val)
            if not ok:
                invalid.append(key)
                continue
            applied[key] = val

        if invalid:
            raise ValueError(f"Gia tri khong hop le cho: {', '.join(invalid)}")

        eff_t_on = float(
            applied.get(
                "ctrl_t_on",
                self.storage.get_cfg(node_id, "ctrl_t_on", defaults) or 28.0,
            )
        )
        eff_t_max = float(
            applied.get(
                "ctrl_t_max",
                self.storage.get_cfg(node_id, "ctrl_t_max", defaults) or 34.0,
            )
        )
        if ("ctrl_t_on" in applied or "ctrl_t_max" in applied) and eff_t_max <= eff_t_on:
            raise ValueError("ctrl_t_max phai lon hon ctrl_t_on")

        for key, val in applied.items():
            self.storage.set_config(f"{node_id}:{key}", val, source="web_local")

        if applied:
            attrs = {f"applied_{k}": v for k, v in applied.items()}
            for t in self.cloud_targets:
                if t.sync_config:
                    t.publish_client_attributes(node_id, attrs)

            if (
                applied.get("mode") == "auto"
                or any(k.startswith("ctrl_") for k in applied)
            ) and self.loop.is_running():
                self.loop.create_task(self.control_engine.sync_node_now(node_id))

        return applied

    def add_node(
        self, node_id: str, offline_after_s: float = DEFAULT_OFFLINE_AFTER_S
    ) -> None:
        nid = node_id.strip()
        if not nid or "/" in nid or " " in nid:
            raise ValueError("node_id khong hop le (khong chua khoang trang hoac '/')")
        nodes = self.cfg.setdefault("nodes", [])
        existing = next((n for n in nodes if str(n["node_id"]) == nid), None)
        if existing is not None:
            existing["offline_after_s"] = float(offline_after_s)
        else:
            nodes.append({"node_id": nid, "offline_after_s": float(offline_after_s)})

        self.mqtt_local.offline_after_s[nid] = float(offline_after_s)
        if self.storage.get_device(nid) is None:
            self.storage.upsert_device(nid, online=0)
        for t in self.cloud_targets:
            t.declare_node(nid)
        save_config(self.cfg, self.save_path)

    def remove_node(self, node_id: str) -> None:
        nodes = self.cfg.get("nodes", [])
        self.cfg["nodes"] = [n for n in nodes if str(n["node_id"]) != node_id]
        self.mqtt_local.offline_after_s.pop(node_id, None)
        for t in self.cloud_targets:
            t.publish_client_attributes(node_id, {"status": "offline"})
            t.disconnect_node(node_id)
            t.known_nodes.discard(node_id)
        self.storage.delete_device(node_id)
        save_config(self.cfg, self.save_path)

    async def update_cloud(self, name: str, data: dict[str, Any]) -> dict[str, Any]:
        clouds = self.cfg.setdefault("clouds", [])
        c_cfg = next((c for c in clouds if str(c["name"]) == name), None)
        if c_cfg is None:
            raise KeyError(f"Khong tim thay cloud: {name}")

        if "host" in data and data["host"] is not None:
            c_cfg["host"] = str(data["host"]).strip()
        if "port" in data and data["port"] is not None:
            c_cfg["port"] = int(data["port"])
        if "tls" in data and data["tls"] is not None:
            c_cfg["tls"] = bool(data["tls"])
        if "sync_config" in data and data["sync_config"] is not None:
            c_cfg["sync_config"] = bool(data["sync_config"])
        if "enabled" in data and data["enabled"] is not None:
            c_cfg["enabled"] = bool(data["enabled"])
        if data.get("token"):
            c_cfg["token"] = str(data["token"]).strip()

        save_config(self.cfg, self.save_path)
        await self._stop_cloud(name)
        self._start_cloud_from_cfg(c_cfg)
        self.bus.publish(
            "connection_status",
            {"source": f"cloud:{name}", "connected": False},
        )
        return {"name": name, "reconnected": name in self._cloud_by_name}

    def update_mqtt_local(self, data: dict[str, Any]) -> dict[str, Any]:
        mqtt_cfg = self.cfg.setdefault("mqtt_local", {})
        if "host" in data and data["host"] is not None:
            mqtt_cfg["host"] = str(data["host"]).strip()
        if "port" in data and data["port"] is not None:
            mqtt_cfg["port"] = int(data["port"])
        if "username" in data and data["username"] is not None:
            mqtt_cfg["username"] = str(data["username"]).strip()
        if "password" in data and data["password"] is not None and data["password"] != "":
            mqtt_cfg["password"] = str(data["password"])

        save_config(self.cfg, self.save_path)

        if self.connect_brokers:
            self.mqtt_local.stop()
        new_mqtt = MqttLocal(
            cfg=mqtt_cfg,
            storage=self.storage,
            bus=self.bus,
            loop=self.loop,
            nodes_cfg=self.cfg.get("nodes", []),
            primary_target=self.primary_target,
        )
        self.mqtt_local = new_mqtt
        self.dispatcher.mqtt = new_mqtt
        if self.connect_brokers:
            self.mqtt_local.start()
        self.bus.publish(
            "connection_status",
            {"source": "mqtt_local", "connected": False},
        )
        return {"host": mqtt_cfg["host"], "port": mqtt_cfg["port"]}
