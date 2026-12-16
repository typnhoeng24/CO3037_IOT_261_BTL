import asyncio
import json
import logging
import threading
from typing import Any, Awaitable, Callable

import paho.mqtt.client as mqtt

log = logging.getLogger("cloud_bridge")

RpcCallback = Callable[["CloudTarget", dict[str, Any]], Awaitable[None]]
AttrCallback = Callable[["CloudTarget", dict[str, Any]], Awaitable[None]]
ConnectedCallback = Callable[["CloudTarget"], Awaitable[None]]
StatusCallback = Callable[["CloudTarget", bool], None]

LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1")
DEFAULT_LOCAL_KEEPALIVE_S = 5
DEFAULT_REMOTE_KEEPALIVE_S = 6
DEFAULT_LOCAL_RECONNECT_MAX_S = 5
DEFAULT_REMOTE_RECONNECT_MAX_S = 10


class CloudTarget:
    """Kết nối ThingsBoard / CoreIOT theo Gateway MQTT API."""

    def __init__(
        self,
        name: str,
        host: str,
        port: int,
        token: str,
        tls: bool = False,
        sync_config: bool = False,
        loop: asyncio.AbstractEventLoop | None = None,
        on_rpc: RpcCallback | None = None,
        on_shared_attributes: AttrCallback | None = None,
        on_connected: ConnectedCallback | None = None,
        on_status_change: StatusCallback | None = None,
        keepalive: int | None = None,
        reconnect_max_delay: int | None = None,
    ) -> None:
        self.name = name
        self.host = host
        self.port = int(port)
        self.tls = bool(tls)
        self.sync_config = bool(sync_config)
        self.loop = loop
        self._on_rpc = on_rpc
        self._on_shared_attributes = on_shared_attributes
        self._on_connected = on_connected
        self._on_status_change = on_status_change

        is_local = self.host.strip().lower() in LOCAL_HOSTS
        default_ka = DEFAULT_LOCAL_KEEPALIVE_S if is_local else DEFAULT_REMOTE_KEEPALIVE_S
        default_max_delay = (
            DEFAULT_LOCAL_RECONNECT_MAX_S if is_local else DEFAULT_REMOTE_RECONNECT_MAX_S
        )
        self.keepalive = max(2, int(keepalive if keepalive is not None else default_ka))
        self.reconnect_max_delay = max(
            1, int(reconnect_max_delay if reconnect_max_delay is not None else default_max_delay)
        )

        self.known_nodes: set[str] = set()
        self.connected = threading.Event()
        self._attr_req_id = 0
        self._req_lock = threading.Lock()

        client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=f"gw-{name}")
        client.username_pw_set(token)
        if self.tls:
            client.tls_set()
        client.reconnect_delay_set(min_delay=1, max_delay=self.reconnect_max_delay)
        client.on_connect = self._on_connect
        client.on_disconnect = self._on_disconnect
        client.on_message = self._on_message
        self.client = client

    def _notify_status(self, connected: bool) -> None:
        if self._on_status_change is None:
            return
        if self.loop is not None and not self.loop.is_closed():
            self.loop.call_soon_threadsafe(self._on_status_change, self, connected)
        else:
            self._on_status_change(self, connected)

    def start(self) -> None:
        log.info(
            "[%s] Ket noi cloud %s:%d (tls=%s, sync_config=%s, keepalive=%ds)",
            self.name, self.host, self.port, self.tls, self.sync_config, self.keepalive,
        )
        self.client.connect_async(self.host, self.port, keepalive=self.keepalive)
        self.client.loop_start()

    def stop(self) -> None:
        was_connected = self.connected.is_set()
        try:
            self.connected.clear()
            self.client.loop_stop()
            self.client.disconnect()
        except Exception:
            log.exception("[%s] Loi khi dong ket noi cloud", self.name)
        if was_connected:
            self._notify_status(False)

    def _schedule_coro(self, coro: Awaitable[None]) -> None:
        if self.loop is None or self.loop.is_closed():
            return
        fut = asyncio.run_coroutine_threadsafe(coro, self.loop)

        def _log_exc(f):
            try:
                f.result()
            except Exception:
                log.exception("[%s] Loi xu ly callback cloud", self.name)

        fut.add_done_callback(_log_exc)

    def _on_connect(self, c, userdata, flags, reason_code, properties) -> None:
        if reason_code.is_failure:
            log.error("[%s] Ket noi cloud that bai: %s", self.name, reason_code)
            if self.connected.is_set():
                self.connected.clear()
                self._notify_status(False)
            return

        for topic in (
            "v1/gateway/rpc",
            "v1/gateway/attributes",
            "v1/gateway/attributes/response",
        ):
            c.subscribe(topic, qos=1)

        for node in sorted(self.known_nodes):
            c.publish("v1/gateway/connect", json.dumps({"device": node}), qos=1)

        was_connected = self.connected.is_set()
        self.connected.set()
        log.info("[%s] Da ket noi cloud (nodes=%d)", self.name, len(self.known_nodes))
        if not was_connected:
            self._notify_status(True)

        if self._on_connected is not None:
            self._schedule_coro(self._on_connected(self))

    def _on_disconnect(self, c, userdata, flags, reason_code, properties) -> None:
        was_connected = self.connected.is_set()
        self.connected.clear()
        log.warning("[%s] Mat ket noi cloud: %s", self.name, reason_code)
        if was_connected:
            self._notify_status(False)

    def _on_message(self, c, userdata, msg: mqtt.MQTTMessage) -> None:
        try:
            payload = json.loads(msg.payload.decode("utf-8"))
        except Exception as exc:
            log.warning("[%s] Payload cloud khong hop le tren %s: %s", self.name, msg.topic, exc)
            return

        if not isinstance(payload, dict):
            return

        if msg.topic == "v1/gateway/rpc":
            if self._on_rpc is not None:
                self._schedule_coro(self._on_rpc(self, payload))
        elif msg.topic in ("v1/gateway/attributes", "v1/gateway/attributes/response"):
            if self.sync_config and self._on_shared_attributes is not None:
                self._schedule_coro(self._on_shared_attributes(self, payload))

    def declare_node(self, node_id: str) -> None:
        self.known_nodes.add(node_id)
        if self.connected.is_set():
            self.client.publish(
                "v1/gateway/connect",
                json.dumps({"device": node_id}),
                qos=1,
            )

    def disconnect_node(self, node_id: str) -> None:
        if self.connected.is_set():
            self.client.publish(
                "v1/gateway/disconnect",
                json.dumps({"device": node_id}),
                qos=1,
            )

    def publish_telemetry(self, batch: dict[str, list[dict[str, Any]]]) -> bool:
        """Chạy trong thread (asyncio.to_thread). True khi broker đã xác nhận (PUBACK)."""
        if not self.connected.is_set():
            return False
        try:
            info = self.client.publish(
                "v1/gateway/telemetry",
                json.dumps(batch),
                qos=1,
            )
            info.wait_for_publish(timeout=5)
            return info.is_published()
        except Exception as exc:
            log.warning("[%s] Gui telemetry that bai: %s", self.name, exc)
            return False

    def publish_client_attributes(self, node_id: str, attrs: dict[str, Any]) -> None:
        if not self.connected.is_set() or not attrs:
            return
        self.client.publish(
            "v1/gateway/attributes",
            json.dumps({node_id: attrs}),
            qos=1,
        )

    def publish_gateway_telemetry(self, values: dict[str, Any]) -> None:
        if not self.connected.is_set():
            return
        self.client.publish(
            "v1/devices/me/telemetry",
            json.dumps(values),
            qos=1,
        )

    def publish_rpc_response(self, device: str, req_id: int, data: dict[str, Any]) -> None:
        if not self.connected.is_set():
            return
        self.client.publish(
            "v1/gateway/rpc",
            json.dumps({"device": device, "id": req_id, "data": data}),
            qos=1,
        )

    def request_shared_attributes(self, node_id: str, keys: list[str]) -> None:
        if not self.connected.is_set() or not keys:
            return
        with self._req_lock:
            self._attr_req_id += 1
            req_id = self._attr_req_id
        payload = {
            "id": req_id,
            "device": node_id,
            "client": False,
            "keys": keys,
        }
        self.client.publish(
            "v1/gateway/attributes/request",
            json.dumps(payload),
            qos=1,
        )
