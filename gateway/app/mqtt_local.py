import asyncio
import json
import logging
import math
import time
from typing import Any

import paho.mqtt.client as mqtt

from app.bus import Bus
from app.models import (
    Ack,
    ActuatorState,
    Command,
    NodeStatus,
    Telemetry,
    VALID_ACK_RESULTS,
    VALID_NODE_STATES,
)
from app.storage import Storage

log = logging.getLogger("mqtt_local")

# Khoảng hợp lệ theo mqtt_contract.md v0.3 mục 4.1 & team_agreements mục 1.11
TEMP_MIN, TEMP_MAX = -40.0, 60.0
HUM_MIN, HUM_MAX = 0.0, 100.0
DUTY_MIN, DUTY_MAX = 0, 100
DEFAULT_OFFLINE_AFTER_S = 8.0
DEFAULT_KEEPALIVE_S = 5
RECONNECT_MIN_DELAY_S = 1
RECONNECT_MAX_DELAY_S = 5


def check_reading_id(last: int | None, reading_id: int) -> tuple[int, bool]:
    """Trả về (số gói mất, có phải gói trùng)."""
    if last is None:
        return 0, False
    if reading_id == last:
        return 0, True           # trùng: bỏ
    if reading_id < last:
        return 0, False          # node khởi động lại: không tính mất gói
    return reading_id - last - 1, False


def _parse_online_status(raw: str) -> bool | None:
    text = raw.strip()
    lower = text.lower()
    if lower in ("online", "1", "true"):
        return True
    if lower in ("offline", "0", "false"):
        return False
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return None
    if isinstance(data, dict):
        if "online" in data:
            return bool(data["online"])
        if "status" in data:
            val = str(data["status"]).strip().lower()
            if val == "online":
                return True
            if val == "offline":
                return False
    return None


class MqttLocal:
    def __init__(
        self,
        cfg: dict[str, Any],
        storage: Storage,
        bus: Bus,
        loop: asyncio.AbstractEventLoop,
        nodes_cfg: list[dict[str, Any]] | None = None,
        primary_target: int = 1,
    ) -> None:
        self.cfg = cfg
        self.storage = storage
        self.bus = bus
        self.loop = loop
        self.primary_target = int(primary_target)

        self.offline_after_s: dict[str, float] = {}
        for n in nodes_cfg or []:
            node_id = str(n["node_id"])
            self.offline_after_s[node_id] = float(
                n.get("offline_after_s", DEFAULT_OFFLINE_AFTER_S)
            )

        client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="gw-local")
        username = cfg.get("username")
        password = cfg.get("password")
        if username:
            client.username_pw_set(username, password)
        self.keepalive = max(2, int(cfg.get("keepalive", DEFAULT_KEEPALIVE_S)))
        client.reconnect_delay_set(
            min_delay=RECONNECT_MIN_DELAY_S, max_delay=RECONNECT_MAX_DELAY_S
        )
        client.on_connect = self._on_connect
        client.on_disconnect = self._on_disconnect
        client.on_message = self._on_message
        self.client = client
        self._connected = False

    def _publish_connection_status(self, connected: bool) -> None:
        if self.loop.is_closed():
            return
        self.loop.call_soon_threadsafe(
            self.bus.publish,
            "connection_status",
            {"source": "mqtt_local", "connected": connected},
        )

    def start(self) -> None:
        host = self.cfg.get("host", "127.0.0.1")
        port = int(self.cfg.get("port", 1883))
        log.info("Ket noi MQTT local %s:%d (keepalive=%ds)", host, port, self.keepalive)
        self.client.connect_async(host, port, keepalive=self.keepalive)
        self.client.loop_start()

    def stop(self) -> None:
        was_connected = self._connected
        self._connected = False
        try:
            self.client.loop_stop()
            self.client.disconnect()
        except Exception:
            log.exception("Loi khi dong MQTT local")
        if was_connected:
            self._publish_connection_status(False)

    def _on_connect(self, client, userdata, flags, reason_code, properties) -> None:
        if reason_code.is_failure:
            log.error("MQTT local ket noi that bai: %s", reason_code)
            if self._connected:
                self._connected = False
                self._publish_connection_status(False)
            return
        was_connected = self._connected
        self._connected = True
        topics = [
            ("site/+/telemetry", 0),
            ("site/+/ack", 1),
            ("site/+/status", 1),
            ("site/hub/status", 1),
        ]
        for topic, qos in topics:
            client.subscribe(topic, qos=qos)
        log.info("MQTT local da ket noi va subscribe cac topic site/+")
        if not was_connected:
            self._publish_connection_status(True)

    def _on_disconnect(self, client, userdata, flags, reason_code, properties) -> None:
        was_connected = self._connected
        self._connected = False
        log.warning("MQTT local mat ket noi: %s", reason_code)
        if was_connected:
            self._publish_connection_status(False)

    def _on_message(self, client, userdata, msg: mqtt.MQTTMessage) -> None:
        self.loop.call_soon_threadsafe(self.handle_message, msg.topic, msg.payload)

    def handle_message(self, topic: str, payload_bytes: bytes) -> None:
        """Xử lý bản tin MQTT trên asyncio event loop."""
        parts = topic.split("/")
        if len(parts) != 3 or parts[0] != "site":
            return
        entity, kind = parts[1], parts[2]
        try:
            text = payload_bytes.decode("utf-8")
        except UnicodeDecodeError:
            log.warning("Payload khong phai UTF-8 tren topic %s", topic)
            return

        if entity == "hub" and kind == "status":
            self._handle_hub_status(text)
        elif kind == "telemetry":
            self._handle_telemetry(entity, text)
        elif kind == "ack":
            self._handle_ack(entity, text)
        elif kind == "status":
            self._handle_node_status(entity, text)

    def _handle_telemetry(self, node_id: str, text: str) -> None:
        try:
            data = json.loads(text)
            reading_id = int(data["reading_id"])
            temperature = float(data["temperature"])
            humidity = float(data["humidity"])
            applied_value = int(data["applied_value"])
            state = str(data["state"]).strip().lower()
        except (json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
            log.warning("Telemetry khong hop le tu %s: %s", node_id, exc)
            return

        if reading_id < 0:
            log.warning("reading_id am tu %s: %d", node_id, reading_id)
            return
        if not (math.isfinite(temperature) and TEMP_MIN <= temperature <= TEMP_MAX):
            log.warning(
                "Nhiet do ngoai khoang [%.1f, %.1f] tu %s: %s",
                TEMP_MIN, TEMP_MAX, node_id, temperature,
            )
            return
        if not (math.isfinite(humidity) and HUM_MIN <= humidity <= HUM_MAX):
            log.warning(
                "Do am ngoai khoang [%.1f, %.1f] tu %s: %s",
                HUM_MIN, HUM_MAX, node_id, humidity,
            )
            return
        if not (DUTY_MIN <= applied_value <= DUTY_MAX):
            log.warning(
                "applied_value ngoai khoang [0, 100] tu %s: %s",
                node_id, applied_value,
            )
            return
        if state not in VALID_NODE_STATES:
            log.warning("state khong hop le tu %s: %s", node_id, state)
            return

        now_ms = int(time.time() * 1000)
        dev = self.storage.get_device(node_id)
        last_rid = dev["last_reading_id"] if dev else None
        was_online = bool(dev["online"]) if dev else False
        prev_node_state = dev["node_state"] if dev else None
        prev_st_row = self.storage.get_state(node_id, self.primary_target)
        prev_applied = int(prev_st_row["value"]) if prev_st_row is not None else None

        lost, is_dup = check_reading_id(last_rid, reading_id)
        if is_dup:
            log.debug("Bo goi trung reading_id=%d tu %s", reading_id, node_id)
            return
        if lost > 0:
            log.warning(
                "Node %s mat %d goi (last_reading_id=%s -> reading_id=%d)",
                node_id, lost, last_rid, reading_id,
            )
        elif last_rid is not None and reading_id < last_rid:
            log.info(
                "Node %s khoi dong lai (reading_id %d -> %d)",
                node_id, last_rid, reading_id,
            )

        tel = Telemetry(
            node_id=node_id,
            ts=now_ms,
            reading_id=reading_id,
            temperature=round(temperature, 1),
            humidity=round(humidity, 1),
            applied_value=applied_value,
            state=state,
        )
        self.storage.save_telemetry(tel)
        self.storage.upsert_device(
            node_id=node_id,
            online=1,
            last_seen=now_ms,
            last_reading_id=reading_id,
            lost_delta=lost,
            node_state=state,
        )
        # Đối chiếu applied_value và state thực tế từ telemetry (mục 1.8)
        self.storage.set_state(node_id, self.primary_target, applied_value, updated_at=now_ms)
        if prev_applied != applied_value or prev_node_state != state:
            self.bus.publish(
                "actuator_state",
                ActuatorState(
                    node_id=node_id,
                    target=self.primary_target,
                    value=applied_value,
                    state=state,
                    ts=now_ms,
                ),
            )

        if not was_online:
            log.info("Node %s online", node_id)
            self.bus.publish(
                "node_status",
                NodeStatus(node_id=node_id, online=True, ts=now_ms, reason="telemetry"),
            )

        self.bus.publish("telemetry", tel)

    def _handle_ack(self, node_id: str, text: str) -> None:
        try:
            data = json.loads(text)
            cmd_id = int(data["cmd_id"])
            target = int(data["target"])
            result = str(data["result"]).strip().lower()
            applied_value = int(data["applied_value"])
            state = str(data["state"]).strip().lower()
        except (json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
            log.warning("ACK khong hop le tu %s: %s", node_id, exc)
            return

        if result not in VALID_ACK_RESULTS:
            log.warning("ACK result khong hop le tu %s: %s", node_id, result)
            return
        if not (DUTY_MIN <= applied_value <= DUTY_MAX):
            log.warning("ACK applied_value khong hop le tu %s: %s", node_id, applied_value)
            return
        if state not in VALID_NODE_STATES:
            log.warning("ACK state khong hop le tu %s: %s", node_id, state)
            return

        ack = Ack(
            node_id=node_id,
            cmd_id=cmd_id,
            target=target,
            result=result,
            applied_value=applied_value,
            state=state,
        )

        # Chỉ cập nhật last_seen/online ở đây; không ghi đè applied_value từ ACK chưa khớp pending
        now_ms = int(time.time() * 1000)
        dev = self.storage.get_device(node_id)
        was_online = bool(dev["online"]) if dev else False
        self.storage.upsert_device(node_id=node_id, online=1, last_seen=now_ms)
        if not was_online:
            self.bus.publish(
                "node_status",
                NodeStatus(node_id=node_id, online=True, ts=now_ms, reason="ack"),
            )

        self.bus.publish("ack", ack)

    def _handle_node_status(self, node_id: str, text: str) -> None:
        online = _parse_online_status(text)
        if online is None:
            log.warning("Trang thai node khong hop le tu %s: %s", node_id, text)
            return
        now_ms = int(time.time() * 1000)
        dev = self.storage.get_device(node_id)
        was_online = bool(dev["online"]) if dev else None
        self.storage.upsert_device(
            node_id=node_id,
            online=1 if online else 0,
            last_seen=now_ms if online else None,
        )
        if was_online != online:
            log.info(
                "Node %s chuyen trang thai -> %s",
                node_id, "online" if online else "offline",
            )
            self.bus.publish(
                "node_status",
                NodeStatus(node_id=node_id, online=online, ts=now_ms, reason="status"),
            )

    def _handle_hub_status(self, text: str) -> None:
        online = _parse_online_status(text)
        if online is None:
            log.warning("Trang thai hub khong hop le: %s", text)
            return
        log.info("Hub trang thai -> %s", "online" if online else "offline")
        if not online:
            now_ms = int(time.time() * 1000)
            known = set(self.offline_after_s.keys())
            for d in self.storage.list_devices():
                known.add(d["node_id"])
            for node_id in sorted(known):
                dev = self.storage.get_device(node_id)
                was_online = bool(dev["online"]) if dev else False
                self.storage.upsert_device(node_id=node_id, online=0)
                if was_online:
                    self.bus.publish(
                        "node_status",
                        NodeStatus(
                            node_id=node_id,
                            online=False,
                            ts=now_ms,
                            reason="hub_offline",
                        ),
                    )

    def publish_cmd(self, cmd: Command) -> None:
        topic = f"site/{cmd.node_id}/cmd"
        payload = json.dumps(
            {
                "cmd_id": cmd.cmd_id,
                "target": cmd.target,
                "value": cmd.value,
                "ttl_s": cmd.ttl_s,
            },
            separators=(",", ":"),
        )
        self.client.publish(topic, payload, qos=1)
        if cmd.source == "lease":
            log.debug(
                "Gia han lease %s: cmd_id=%d target=%d value=%d ttl_s=%d",
                topic, cmd.cmd_id, cmd.target, cmd.value, cmd.ttl_s,
            )
        else:
            log.info(
                "Gui lenh %s: cmd_id=%d target=%d value=%d ttl_s=%d source=%s",
                topic, cmd.cmd_id, cmd.target, cmd.value, cmd.ttl_s, cmd.source,
            )

    async def offline_watchdog_loop(self, check_interval_s: float = 1.0) -> None:
        while True:
            try:
                now_ms = int(time.time() * 1000)
                for dev in self.storage.list_devices():
                    if not dev["online"]:
                        continue
                    node_id = dev["node_id"]
                    last_seen = dev["last_seen"]
                    if last_seen is None:
                        continue
                    timeout_ms = int(
                        self.offline_after_s.get(node_id, DEFAULT_OFFLINE_AFTER_S) * 1000
                    )
                    if now_ms - int(last_seen) > timeout_ms:
                        log.warning("Node %s qua han %dms -> offline", node_id, timeout_ms)
                        self.storage.upsert_device(node_id=node_id, online=0)
                        self.bus.publish(
                            "node_status",
                            NodeStatus(
                                node_id=node_id,
                                online=False,
                                ts=now_ms,
                                reason="timeout",
                            ),
                        )
            except Exception:
                log.exception("Loi trong offline_watchdog_loop")
            await asyncio.sleep(check_interval_s)
