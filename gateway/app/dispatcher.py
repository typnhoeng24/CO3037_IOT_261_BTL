import asyncio
import logging
import time
from typing import Any, Protocol

from app.bus import Bus
from app.models import (
    Ack,
    ActuatorState,
    Command,
    STATUS_OK,
    STATUS_REJECTED,
    STATUS_TIMEOUT,
)
from app.storage import Storage

log = logging.getLogger("dispatcher")


class CommandPublisher(Protocol):
    def publish_cmd(self, cmd: Command) -> None: ...


class Dispatcher:
    def __init__(
        self,
        cfg: dict[str, Any],
        storage: Storage,
        bus: Bus,
        mqtt: CommandPublisher,
    ) -> None:
        disp_cfg = cfg.get("dispatcher", {})
        self.ack_timeout: float = float(disp_cfg.get("ack_timeout_s", 1.0))
        self.max_retries: int = int(disp_cfg.get("max_retries", 3))
        self.defaults: dict[str, Any] = dict(cfg.get("defaults", {}))
        self.storage = storage
        self.bus = bus
        self.mqtt = mqtt
        self.pending: dict[int, asyncio.Future[Ack]] = {}
        self._ack_q = self.bus.subscribe("ack")

    def cfg_mode(self, node_id: str) -> str:
        return str(self.storage.get_cfg(node_id, "mode", self.defaults) or "auto")

    async def send(self, cmd: Command) -> int:
        if cmd.source == "auto" and self.cfg_mode(cmd.node_id) == "manual":
            log.info(
                "Tu choi lenh auto cho %s target=%d vi dang o che do manual",
                cmd.node_id, cmd.target,
            )
            return STATUS_REJECTED

        cmd.cmd_id = self.storage.next_cmd_id()
        created_at = int(time.time() * 1000)
        fut: asyncio.Future[Ack] = asyncio.get_running_loop().create_future()
        self.pending[cmd.cmd_id] = fut

        try:
            for attempt in range(1 + self.max_retries):
                self.mqtt.publish_cmd(cmd)  # cùng cmd_id mỗi lần thử lại
                try:
                    ack = await asyncio.wait_for(asyncio.shield(fut), self.ack_timeout)
                    acked_at = int(time.time() * 1000)
                    self.storage.log_command(
                        cmd,
                        ack.status,
                        attempt,
                        created_at=created_at,
                        acked_at=acked_at,
                    )
                    if ack.status == STATUS_OK:
                        self.storage.set_state(
                            ack.node_id, ack.target, ack.value, updated_at=acked_at
                        )
                        self.bus.publish(
                            "actuator_state",
                            ActuatorState(
                                node_id=ack.node_id,
                                target=ack.target,
                                value=ack.value,
                                ts=acked_at,
                            ),
                        )
                    return ack.status
                except asyncio.TimeoutError:
                    log.warning(
                        "Timeout cho ACK cmd_id=%d (lan %d/%d)",
                        cmd.cmd_id, attempt + 1, 1 + self.max_retries,
                    )
                    continue

            self.storage.log_command(
                cmd,
                STATUS_TIMEOUT,
                self.max_retries,
                created_at=created_at,
                acked_at=None,
            )
            log.error("Lenh cmd_id=%d timeout sau %d lan thu lai", cmd.cmd_id, self.max_retries)
            return STATUS_TIMEOUT
        finally:
            self.pending.pop(cmd.cmd_id, None)

    def handle_ack(self, ack: Ack) -> None:
        fut = self.pending.get(ack.cmd_id)
        if fut is not None and not fut.done():
            fut.set_result(ack)

    async def run_ack_listener(self) -> None:
        while True:
            try:
                ack: Ack = await self._ack_q.get()
                self.handle_ack(ack)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Loi trong run_ack_listener")
