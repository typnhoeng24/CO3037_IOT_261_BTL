"""CoreIOT / ThingsBoard Gateway MQTT API client (paho-mqtt v2)."""

from __future__ import annotations

import json
import logging
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable

import paho.mqtt.client as mqtt

from coreiot.mock_gateway.config import CONTROL_SHARED_KEYS, GatewayConfig
from coreiot.mock_gateway.fan_controller import FanController

logger = logging.getLogger(__name__)

# CoreIOT / ThingsBoard Gateway MQTT topics (PLAN.md section 3.2)
TOPIC_GATEWAY_TELEMETRY = "v1/devices/me/telemetry"
TOPIC_CHILD_CONNECT = "v1/gateway/connect"
TOPIC_CHILD_DISCONNECT = "v1/gateway/disconnect"
TOPIC_CHILD_TELEMETRY = "v1/gateway/telemetry"
TOPIC_CHILD_ATTRIBUTES = "v1/gateway/attributes"
TOPIC_CHILD_ATTRIBUTES_REQ = "v1/gateway/attributes/request"
TOPIC_CHILD_ATTRIBUTES_RESP = "v1/gateway/attributes/response"
TOPIC_CHILD_RPC = "v1/gateway/rpc"


@dataclass
class GatewayCounters:
    """Message counters for observability and CLI status reporting."""

    telemetry_sent: int = 0
    backfill_sent: int = 0
    heartbeat_sent: int = 0
    client_attrs_sent: int = 0
    shared_attrs_received: int = 0
    rpc_handled: int = 0


def _now_ms() -> int:
    """Return current UTC epoch timestamp in milliseconds."""
    return int(time.time() * 1000)


class CoreIOTMockGateway:
    """Mock IoT Gateway speaking the CoreIOT/ThingsBoard Gateway MQTT API."""

    def __init__(
        self,
        config: GatewayConfig,
        controller: FanController | None = None,
        *,
        dry_run: bool = False,
        output_fn: Callable[[str], None] = print,
    ) -> None:
        self.config: GatewayConfig = config
        self.controller: FanController = controller if controller is not None else FanController()
        self.dry_run: bool = dry_run
        self._output: Callable[[str], None] = output_fn

        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._scheduler_thread: threading.Thread | None = None
        self._client: mqtt.Client | None = None

        self._connected: bool = False
        self._start_monotonic: float = time.monotonic()
        self._last_sync_ts: int = _now_ms()
        self._queue_size: int = 0
        self._next_attr_req_id: int = 1
        self._pending_attr_requests: dict[int, str] = {}
        self.counters = GatewayCounters()

    @property
    def is_connected(self) -> bool:
        """Return True if connected to CoreIOT (or active in dry-run mode)."""
        with self._lock:
            return self._connected

    def start(self) -> None:
        """Connect to CoreIOT (or initialize dry-run) and start background loops."""
        with self._lock:
            self._start_monotonic = time.monotonic()
            self._stop_event.clear()

        if self.dry_run:
            with self._lock:
                self._connected = True
            self._emit("[DRY-RUN] Started without MQTT broker connection.")
            self._on_session_ready()
        else:
            if not self.config.token:
                raise ValueError(
                    "COREIOT_TOKEN is empty. Set COREIOT_TOKEN in coreiot/mock_gateway/.env "
                    "or run with --dry-run."
                )
            self._connect_mqtt()

        self._scheduler_thread = threading.Thread(
            target=self._scheduler_loop,
            name="coreiot-mock-scheduler",
            daemon=True,
        )
        self._scheduler_thread.start()

    def stop(self) -> None:
        """Stop background loops and cleanly disconnect from CoreIOT."""
        self._stop_event.set()
        if self._scheduler_thread is not None and self._scheduler_thread.is_alive():
            self._scheduler_thread.join(timeout=3.0)
        self._scheduler_thread = None

        if self._client is not None:
            try:
                self._client.loop_stop()
                self._client.disconnect()
            except Exception as exc:  # pragma: no cover - defensive cleanup
                logger.warning("Error during MQTT disconnect: %s", exc)
            finally:
                self._client = None

        with self._lock:
            self._connected = False

    # ------------------------------------------------------------------
    # Public actions for CLI scenarios
    # ------------------------------------------------------------------

    def send_telemetry(
        self,
        *,
        ts_ms: int | None = None,
        values: dict[str, Any] | None = None,
        is_backfill: bool = False,
    ) -> dict[str, Any]:
        """Publish a telemetry packet for the child device."""
        with self._lock:
            timestamp = _now_ms() if ts_ms is None else int(ts_ms)
            telemetry_values = (
                dict(values)
                if values is not None
                else self.controller.state.to_telemetry_values()
            )
            payload: dict[str, Any] = {
                self.config.child_device: [
                    {
                        "ts": timestamp,
                        "values": telemetry_values,
                    }
                ]
            }
            self._publish(TOPIC_CHILD_TELEMETRY, payload)
            if is_backfill:
                self.counters.backfill_sent += 1
            else:
                self.counters.telemetry_sent += 1
                self._last_sync_ts = timestamp
            return payload

    def send_heartbeat(self) -> dict[str, Any]:
        """Publish Gateway health heartbeat to v1/devices/me/telemetry."""
        with self._lock:
            nodes_online = 1 if self.controller.state.status == "online" else 0
            uptime_s = int(time.monotonic() - self._start_monotonic)
            payload: dict[str, Any] = {
                "nodes_online": nodes_online,
                "queue_size": self._queue_size,
                "last_sync_ts": self._last_sync_ts,
                "uptime_s": uptime_s,
            }
            self._publish(TOPIC_GATEWAY_TELEMETRY, payload)
            self.counters.heartbeat_sent += 1
            return payload

    def send_backfill(
        self,
        minutes_ago: float = 5.0,
        temperature: float = 40.0,
        humidity: float = 90.0,
    ) -> dict[str, Any]:
        """Publish a historical backfill telemetry packet with ts in the past."""
        ts_ms = _now_ms() - int(minutes_ago * 60_000)
        with self._lock:
            fan_duty = self.controller.state.fan_duty
        values = {
            "temperature": round(float(temperature), 2),
            "humidity": round(float(humidity), 2),
            "fan_duty": fan_duty,
        }
        return self.send_telemetry(ts_ms=ts_ms, values=values, is_backfill=True)

    def set_temperature(self, temperature: float) -> dict[str, Any]:
        """Update temperature, publish changed client attributes, and send telemetry."""
        with self._lock:
            changed = self.controller.update_temperature(temperature)
            if changed:
                self._publish_client_attributes(changed)
            if self.controller.state.status == "online":
                self.send_telemetry()
            return changed

    def set_humidity(self, humidity: float) -> None:
        """Update humidity and send immediate telemetry when online."""
        with self._lock:
            self.controller.update_humidity(humidity)
            if self.controller.state.status == "online":
                self.send_telemetry()

    def apply_local_config(self, key: str, value: Any) -> dict[str, Any]:
        """Simulate local web config change and publish applied_* Client Attributes."""
        with self._lock:
            changed = self.controller.update_from_local(key, value)
            if changed:
                self._publish_client_attributes(changed)
            return changed

    def set_child_offline(self) -> dict[str, Any]:
        """Mark child device offline: publish status='offline' then disconnect."""
        with self._lock:
            changed = self.controller.set_status("offline")
            # Always emit status='offline' + disconnect so T12 alarm triggers reliably
            self._publish_client_attributes({"status": "offline"})
            self._publish(TOPIC_CHILD_DISCONNECT, {"device": self.config.child_device})
            return changed or {"status": "offline"}

    def set_child_online(self) -> dict[str, Any]:
        """Mark child device online: connect child then publish status='online'."""
        with self._lock:
            changed = self.controller.set_status("online")
            self._publish(TOPIC_CHILD_CONNECT, {"device": self.config.child_device})
            self._publish_client_attributes({"status": "online"})
            return changed or {"status": "online"}

    def set_node_state(self, node_state: str) -> dict[str, Any]:
        """Switch node_state ('failsafe' or 'ok') and publish changed Client Attributes."""
        with self._lock:
            changed = self.controller.set_node_state(node_state)
            if changed:
                self._publish_client_attributes(changed)
            if self.controller.state.status == "online":
                self.send_telemetry()
            return changed

    def request_shared_attributes(self) -> None:
        """Request all control Shared Attributes from CoreIOT one key at a time."""
        with self._lock:
            for key in CONTROL_SHARED_KEYS:
                req_id = self._next_attr_req_id
                self._next_attr_req_id += 1
                self._pending_attr_requests[req_id] = key
                payload = {
                    "id": req_id,
                    "device": self.config.child_device,
                    "client": False,
                    "key": key,
                }
                self._publish(TOPIC_CHILD_ATTRIBUTES_REQ, payload)

    def get_status_snapshot(self) -> dict[str, Any]:
        """Return a thread-safe snapshot of gateway & node1 state and counters."""
        with self._lock:
            st = self.controller.state
            return {
                "mode_runtime": "dry-run" if self.dry_run else "mqtt",
                "connected": self._connected,
                "host": self.config.host,
                "port": self.config.port,
                "gateway_device": self.config.gateway_device,
                "child_device": self.config.child_device,
                "uptime_s": int(time.monotonic() - self._start_monotonic),
                "node_state": {
                    "status": st.status,
                    "node_state": st.node_state,
                    "temperature": st.temperature,
                    "humidity": st.humidity,
                    "fan_duty": st.fan_duty,
                    "mode": st.mode,
                    "ctrl_t_on": st.ctrl_t_on,
                    "ctrl_t_max": st.ctrl_t_max,
                    "ctrl_hyst": st.ctrl_hyst,
                },
                "counters": {
                    "telemetry_sent": self.counters.telemetry_sent,
                    "backfill_sent": self.counters.backfill_sent,
                    "heartbeat_sent": self.counters.heartbeat_sent,
                    "client_attrs_sent": self.counters.client_attrs_sent,
                    "shared_attrs_received": self.counters.shared_attrs_received,
                    "rpc_handled": self.counters.rpc_handled,
                },
            }

    # ------------------------------------------------------------------
    # MQTT setup & callbacks (paho-mqtt v2 CallbackAPIVersion.VERSION2)
    # ------------------------------------------------------------------

    def _connect_mqtt(self) -> None:
        client = mqtt.Client(
            callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
            client_id=f"{self.config.gateway_device}-mock",
        )
        client.username_pw_set(username=self.config.token, password="")
        client.on_connect = self._on_connect
        client.on_disconnect = self._on_disconnect
        client.on_message = self._on_message
        client.reconnect_delay_set(min_delay=1, max_delay=30)

        self._client = client
        client.connect(self.config.host, self.config.port, keepalive=60)
        client.loop_start()

    def _on_connect(
        self,
        client: mqtt.Client,
        _userdata: Any,
        _flags: Any,
        reason_code: Any,
        _properties: Any,
    ) -> None:
        if getattr(reason_code, "is_failure", False):
            self._emit(f"[MQTT] Connection failed: {reason_code}")
            return

        with self._lock:
            self._connected = True

        self._emit(f"[MQTT] Connected to {self.config.host}:{self.config.port}")
        client.subscribe(TOPIC_CHILD_ATTRIBUTES, qos=1)
        client.subscribe(TOPIC_CHILD_ATTRIBUTES_RESP, qos=1)
        client.subscribe(TOPIC_CHILD_RPC, qos=1)
        self._on_session_ready()

    def _on_disconnect(
        self,
        _client: mqtt.Client,
        _userdata: Any,
        _disconnect_flags: Any,
        reason_code: Any,
        _properties: Any,
    ) -> None:
        with self._lock:
            self._connected = False
        self._emit(f"[MQTT] Disconnected (reason={reason_code})")

    def _on_message(
        self,
        _client: mqtt.Client,
        _userdata: Any,
        message: mqtt.MQTTMessage,
    ) -> None:
        topic = message.topic
        try:
            raw_text = message.payload.decode("utf-8")
            payload = json.loads(raw_text)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            logger.warning("Ignoring invalid JSON on %s: %s", topic, exc)
            return

        if not isinstance(payload, dict):
            return

        if topic == TOPIC_CHILD_ATTRIBUTES:
            self._handle_shared_attribute_push(payload)
        elif topic == TOPIC_CHILD_ATTRIBUTES_RESP:
            self._handle_shared_attribute_response(payload)
        elif topic == TOPIC_CHILD_RPC:
            self._handle_rpc_message(payload)

    def _on_session_ready(self) -> None:
        """Run gateway bootstrap sequence on initial connect or reconnect."""
        with self._lock:
            if self.controller.state.status == "online":
                self._publish(TOPIC_CHILD_CONNECT, {"device": self.config.child_device})
            self._publish_client_attributes(self.controller.state.to_client_attributes())
            self.request_shared_attributes()

    # ------------------------------------------------------------------
    # Inbound message handlers
    # ------------------------------------------------------------------

    def _handle_shared_attribute_push(self, payload: dict[str, Any]) -> None:
        """Handle Shared Attribute updates pushed on v1/gateway/attributes."""
        if payload.get("device") != self.config.child_device:
            return
        data = payload.get("data")
        if not isinstance(data, dict):
            return

        self._apply_cloud_shared_attributes(data)

    def _handle_shared_attribute_response(self, payload: dict[str, Any]) -> None:
        """Handle responses to v1/gateway/attributes/request."""
        if payload.get("device") != self.config.child_device:
            return

        req_id = payload.get("id")
        with self._lock:
            requested_key = (
                self._pending_attr_requests.pop(req_id, None)
                if isinstance(req_id, int)
                else None
            )

        data: dict[str, Any] = {}
        if isinstance(payload.get("values"), dict):
            data.update(payload["values"])
        elif requested_key is not None and "value" in payload and payload["value"] is not None:
            data[requested_key] = payload["value"]

        if data:
            self._apply_cloud_shared_attributes(data)

    def _apply_cloud_shared_attributes(self, data: dict[str, Any]) -> None:
        """Apply cloud Shared Attributes with anti-loop check and confirm applied_*."""
        with self._lock:
            self.counters.shared_attrs_received += 1
            changed = self.controller.update_from_cloud(data)
            if changed:
                self._emit(f"[SYNC] Applied cloud Shared Attrs {data} -> {changed}")
                self._publish_client_attributes(changed)
            else:
                self._emit(f"[SYNC] Ignored/unchanged cloud Shared Attrs {data} (anti-loop)")

    def _handle_rpc_message(self, payload: dict[str, Any]) -> None:
        """Handle inbound RPC request on v1/gateway/rpc and send response."""
        if payload.get("device") != self.config.child_device:
            return

        data = payload.get("data")
        if not isinstance(data, dict) or "method" not in data or "id" not in data:
            # Ignore our own RPC response echoes or malformed payloads
            return

        rpc_id = data["id"]
        method = str(data["method"])
        params = data.get("params")

        with self._lock:
            response_data = self.controller.handle_rpc(method, params)
            changed_attrs = self.controller.pop_last_rpc_client_attrs()
            self.counters.rpc_handled += 1

            response_payload = {
                "device": self.config.child_device,
                "id": rpc_id,
                "data": response_data,
            }
            self._emit(f"[RPC] {method}({params}) -> {response_data}")
            self._publish(TOPIC_CHILD_RPC, response_payload)
            if changed_attrs:
                self._publish_client_attributes(changed_attrs)

    # ------------------------------------------------------------------
    # Background scheduler & publish helpers
    # ------------------------------------------------------------------

    def _scheduler_loop(self) -> None:
        """Periodically publish child telemetry (2s) and gateway heartbeat (10s)."""
        next_telemetry = time.monotonic()
        next_heartbeat = time.monotonic()

        while not self._stop_event.is_set():
            now = time.monotonic()
            if self.is_connected:
                if now >= next_telemetry:
                    with self._lock:
                        if self.controller.state.status == "online":
                            self.send_telemetry()
                    next_telemetry = now + self.config.telemetry_interval_s

                if now >= next_heartbeat:
                    self.send_heartbeat()
                    next_heartbeat = now + self.config.heartbeat_interval_s

            sleep_for = min(
                0.2,
                max(0.05, min(next_telemetry, next_heartbeat) - time.monotonic()),
            )
            self._stop_event.wait(timeout=sleep_for)

    def _publish_client_attributes(self, attrs: dict[str, Any]) -> None:
        """Publish changed Client Attributes for the child device."""
        if not attrs:
            return
        payload = {self.config.child_device: attrs}
        self._publish(TOPIC_CHILD_ATTRIBUTES, payload)
        self.counters.client_attrs_sent += 1

    def _publish(self, topic: str, payload: dict[str, Any]) -> None:
        """Serialize payload to JSON and publish to MQTT (or print in dry-run)."""
        serialized = json.dumps(payload, separators=(",", ":"))
        if self.dry_run:
            self._emit(f"[DRY-RUN] PUB {topic} | {serialized}")
            return

        if self._client is None:
            logger.warning("Cannot publish to %s: MQTT client not initialized", topic)
            return

        info = self._client.publish(topic, serialized, qos=1)
        if info.rc != mqtt.MQTT_ERR_SUCCESS:
            logger.warning("Failed to publish to %s (rc=%s)", topic, info.rc)

    def _emit(self, text: str) -> None:
        self._output(text)
