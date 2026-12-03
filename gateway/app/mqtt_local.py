import asyncio
import json
import logging
import time
from typing import Any

import paho.mqtt.client as mqtt

from app.bus import Bus
from app.models import Ack, Command, NodeStatus, Telemetry
from app.storage import Storage

log = logging.getLogger("mqtt_local")

TEMP_MIN, TEMP_MAX = -40.0, 125.0
HUM_MIN, HUM_MAX = 0.0, 100.0


def check_seq(last: int | None, seq: int) -> tuple[int, bool]:
    """Trả về (số gói mất, có phải gói trùng)."""
    if last is None:
        return 0, False
    if seq == last:
        return 0, True           # trùng: bỏ
    if seq < last:
        return 0, False          # node khởi động lại: không tính mất gói
    return seq - last - 1, False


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
    ) -> None:
        self.cfg = cfg
        self.storage = storage
        self.bus = bus
        self.loop = loop

        self.offline_after_s: dict[str, float] = {}
        for n in nodes_cfg or []:
            node_id = str(n["node_id"])
            self.offline_after_s[node_id] = float(n.get("offline_after_s", 15))

        client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="gw-local")
        username = cfg.get("username")
        password = cfg.get("password")
        if username:
            client.username_pw_set(username, password)
        client.reconnect_delay_set(min_delay=1, max_delay=30)
        client.on_connect = self._on_connect
        client.on_disconnect = self._on_disconnect
        client.on_message = self._on_message
        self.client = client
        self._connected = False

    def start(self) -> None:
        host = self.cfg.get("host", "127.0.0.1")
        port = int(self.cfg.get("port", 1883))
        log.info("Ket noi MQTT local %s:%d", host, port)
        self.client.connect_async(host, port, keepalive=30)
        self.client.loop_start()

    def stop(self) -> None:
        try:
            self.client.loop_stop()
            self.client.disconnect()
        except Exception:
            log.exception("Loi khi dong MQTT local")

    def _on_connect(self, client, userdata, flags, reason_code, properties) -> None:
        if reason_code.is_failure:
            log.error("MQTT local ket noi that bai: %s", reason_code)
            return
        self._connected = True
        topics = [
            ("site/+/telemetry", 1),
            ("site/+/ack", 1),
            ("site/+/status", 1),
            ("site/hub/status", 1),
        ]
        for topic, qos in topics:
            client.subscribe(topic, qos=qos)
        log.info("MQTT local da ket noi va subscribe cac topic site/+")

    def _on_disconnect(self, client, userdata, flags, reason_code, properties) -> None:
        self._connected = False
        log.warning("MQTT local mat ket noi: %s", reason_code)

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
            seq = int(data["seq"])
            temperature = float(data["temperature"])
            humidity = float(data["humidity"])
        except (json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
            log.warning("Telemetry khong hop le tu %s: %s", node_id, exc)
            return

        if not (TEMP_MIN <= temperature <= TEMP_MAX):
            log.warning("Nhiet do ngoai khoang [%.1f, %.1f] tu %s: %s", TEMP_MIN, TEMP_MAX, node_id, temperature)
            return
        if not (HUM_MIN <= humidity <= HUM_MAX):
            log.warning("Do am ngoai khoang [%.1f, %.1f] tu %s: %s", HUM_MIN, HUM_MAX, node_id, humidity)
            return

        now_ms = int(time.time() * 1000)
        dev = self.storage.get_device(node_id)
        last_seq = dev["last_seq"] if dev else None
        was_online = bool(dev["online"]) if dev else False

        lost, is_dup = check_seq(last_seq, seq)
        if is_dup:
            log.debug("Bo goi trung seq=%d tu %s", seq, node_id)
            return
        if lost > 0:
            log.warning("Node %s mat %d goi (last_seq=%s -> seq=%d)", node_id, lost, last_seq, seq)
        elif last_seq is not None and seq < last_seq:
            log.info("Node %s khoi dong lai (seq %d -> %d)", node_id, last_seq, seq)

        tel = Telemetry(
            node_id=node_id,
            ts=now_ms,
            seq=seq,
            temperature=temperature,
            humidity=humidity,
        )
        self.storage.save_telemetry(tel)
        self.storage.upsert_device(
            node_id=node_id,
            online=1,
            last_seen=now_ms,
            last_seq=seq,
            lost_delta=lost,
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
            ack = Ack(
                node_id=node_id,
                cmd_id=int(data["cmd_id"]),
                target=int(data["target"]),
                value=int(data["value"]),
                status=int(data["status"]),
            )
        except (json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
            log.warning("ACK khong hop le tu %s: %s", node_id, exc)
            return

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
            log.info("Node %s chuyen trang thai -> %s", node_id, "online" if online else "offline")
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
                        NodeStatus(node_id=node_id, online=False, ts=now_ms, reason="hub_offline"),
                    )

    def publish_cmd(self, cmd: Command) -> None:
        topic = f"site/{cmd.node_id}/cmd"
        payload = json.dumps(
            {"cmd_id": cmd.cmd_id, "target": cmd.target, "value": cmd.value}
        )
        self.client.publish(topic, payload, qos=1)
        log.info(
            "Gui lenh %s: cmd_id=%d target=%d value=%d source=%s",
            topic, cmd.cmd_id, cmd.target, cmd.value, cmd.source,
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
                    timeout_ms = int(self.offline_after_s.get(node_id, 15.0) * 1000)
                    if now_ms - int(last_seen) > timeout_ms:
                        log.warning("Node %s qua han %dms -> offline", node_id, timeout_ms)
                        self.storage.upsert_device(node_id=node_id, online=0)
                        self.bus.publish(
                            "node_status",
                            NodeStatus(node_id=node_id, online=False, ts=now_ms, reason="timeout"),
                        )
            except Exception:
                log.exception("Loi trong offline_watchdog_loop")
            await asyncio.sleep(check_interval_s)
