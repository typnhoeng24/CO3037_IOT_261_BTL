import asyncio
import logging
import time
from dataclasses import dataclass
from typing import Any, Protocol

from app.bus import Bus
from app.models import (
    Ack,
    ActuatorState,
    Command,
    CommandResult,
    RESULT_APPLIED,
    RESULT_INVALID,
    RESULT_REJECTED,
    RESULT_SUPERSEDED,
    RESULT_TIMEOUT,
)
from app.storage import Storage

log = logging.getLogger("dispatcher")


class CommandPublisher(Protocol):
    def publish_cmd(self, cmd: Command) -> None: ...


@dataclass
class _InFlight:
    cmd_id: int
    future: asyncio.Future[Ack | None]
    superseded: bool = False


class Dispatcher:
    """Điều phối lệnh xuống node theo mqtt_contract.md v0.3 mục 6.

    - Tối đa 1 lệnh đổi giá trị chờ ACK (in-flight) mỗi node; lệnh mới hủy retry lệnh cũ.
    - Lệnh đổi giá trị: timeout 0.5 s, retry tối đa 2 lần cùng cmd_id.
    - Lệnh gia hạn lease (wait_ack=False): bỏ qua nếu đang có lệnh in-flight, không chờ ACK,
      không retry, không ghi bảng commands.
    """

    def __init__(
        self,
        cfg: dict[str, Any],
        storage: Storage,
        bus: Bus,
        mqtt: CommandPublisher,
    ) -> None:
        disp_cfg = cfg.get("dispatcher", {})
        self.ack_timeout: float = float(disp_cfg.get("ack_timeout_s", 0.5))
        self.max_retries: int = int(disp_cfg.get("max_retries", 2))
        self.default_ttl_s: int = int(disp_cfg.get("default_ttl_s", 6))
        self.defaults: dict[str, Any] = dict(cfg.get("defaults", {}))
        self.storage = storage
        self.bus = bus
        self.mqtt = mqtt
        self._in_flight: dict[str, _InFlight] = {}
        self._ack_q = self.bus.subscribe("ack")

    def cfg_mode(self, node_id: str) -> str:
        return str(self.storage.get_cfg(node_id, "mode", self.defaults) or "auto")

    def has_in_flight(self, node_id: str) -> bool:
        slot = self._in_flight.get(node_id)
        return slot is not None and not slot.superseded and not slot.future.done()

    async def send(self, cmd: Command) -> CommandResult:
        if cmd.target <= 0 or not (0 <= int(cmd.value) <= 100):
            log.warning(
                "Tu choi lenh khong hop le cho %s: target=%s value=%s",
                cmd.node_id, cmd.target, cmd.value,
            )
            return CommandResult(cmd_id=0, result=RESULT_INVALID)

        cmd.value = int(cmd.value)
        if cmd.ttl_s <= 0:
            cmd.ttl_s = self.default_ttl_s

        if cmd.source == "auto" and self.cfg_mode(cmd.node_id) == "manual":
            log.info(
                "Tu choi lenh auto cho %s target=%d vi dang o che do manual",
                cmd.node_id, cmd.target,
            )
            return CommandResult(cmd_id=0, result=RESULT_REJECTED)

        # Lệnh gia hạn lease: bỏ qua nếu đang có lệnh đổi giá trị chờ ACK
        if not cmd.wait_ack or cmd.source == "lease":
            if self.has_in_flight(cmd.node_id):
                log.debug(
                    "Bo qua gia han lease cho %s vi dang co lenh in-flight",
                    cmd.node_id,
                )
                return CommandResult(cmd_id=0, result=RESULT_SUPERSEDED)
            cmd.cmd_id = self.storage.next_cmd_id()
            self.mqtt.publish_cmd(cmd)
            return CommandResult(cmd_id=cmd.cmd_id, result=RESULT_APPLIED)

        # Lệnh đổi giá trị: hủy lệnh cũ đang chờ ACK của cùng node (hàng đợi 1 phần tử)
        prev = self._in_flight.get(cmd.node_id)
        if prev is not None and not prev.superseded:
            prev.superseded = True
            if not prev.future.done():
                prev.future.set_result(None)
            log.info(
                "Lenh moi cho %s huy retry lenh cu cmd_id=%d",
                cmd.node_id, prev.cmd_id,
            )

        cmd.cmd_id = self.storage.next_cmd_id()
        created_at = int(time.time() * 1000)
        t0 = time.monotonic()
        fut: asyncio.Future[Ack | None] = asyncio.get_running_loop().create_future()
        slot = _InFlight(cmd_id=cmd.cmd_id, future=fut)
        self._in_flight[cmd.node_id] = slot

        try:
            for attempt in range(1 + self.max_retries):
                if slot.superseded:
                    return self._finish_superseded(cmd, attempt, created_at, t0)

                self.mqtt.publish_cmd(cmd)  # cùng cmd_id mỗi lần thử lại
                try:
                    ack = await asyncio.wait_for(asyncio.shield(fut), self.ack_timeout)
                except asyncio.TimeoutError:
                    if slot.superseded:
                        return self._finish_superseded(cmd, attempt, created_at, t0)
                    log.warning(
                        "Timeout cho ACK %s cmd_id=%d (lan %d/%d)",
                        cmd.node_id, cmd.cmd_id, attempt + 1, 1 + self.max_retries,
                    )
                    continue

                if slot.superseded or ack is None:
                    return self._finish_superseded(cmd, attempt, created_at, t0)

                acked_at = int(time.time() * 1000)
                latency_ms = int((time.monotonic() - t0) * 1000)
                self.storage.log_command(
                    cmd,
                    result=ack.result,
                    retries=attempt,
                    applied_value=ack.applied_value,
                    node_state=ack.state,
                    created_at=created_at,
                    acked_at=acked_at,
                )

                dev = self.storage.get_device(ack.node_id)
                prev_node_state = dev["node_state"] if dev else None
                prev_st = self.storage.get_state(ack.node_id, ack.target)
                prev_val = int(prev_st["value"]) if prev_st is not None else None

                self.storage.upsert_device(
                    node_id=ack.node_id,
                    online=1,
                    last_seen=acked_at,
                    node_state=ack.state,
                )
                self.storage.set_state(
                    ack.node_id, ack.target, ack.applied_value, updated_at=acked_at
                )

                if prev_val != ack.applied_value or prev_node_state != ack.state:
                    self.bus.publish(
                        "actuator_state",
                        ActuatorState(
                            node_id=ack.node_id,
                            target=ack.target,
                            value=ack.applied_value,
                            state=ack.state,
                            ts=acked_at,
                        ),
                    )

                return CommandResult(
                    cmd_id=cmd.cmd_id,
                    result=ack.result,
                    applied_value=ack.applied_value,
                    state=ack.state,
                    retries=attempt,
                    latency_ms=latency_ms,
                )

            latency_ms = int((time.monotonic() - t0) * 1000)
            self.storage.log_command(
                cmd,
                result=RESULT_TIMEOUT,
                retries=self.max_retries,
                created_at=created_at,
                acked_at=None,
            )
            log.error(
                "Lenh %s cmd_id=%d timeout sau %d lan thu lai",
                cmd.node_id, cmd.cmd_id, self.max_retries,
            )
            return CommandResult(
                cmd_id=cmd.cmd_id,
                result=RESULT_TIMEOUT,
                retries=self.max_retries,
                latency_ms=latency_ms,
            )
        finally:
            if self._in_flight.get(cmd.node_id) is slot:
                self._in_flight.pop(cmd.node_id, None)

    def _finish_superseded(
        self,
        cmd: Command,
        attempt: int,
        created_at: int,
        t0: float,
    ) -> CommandResult:
        latency_ms = int((time.monotonic() - t0) * 1000)
        self.storage.log_command(
            cmd,
            result=RESULT_SUPERSEDED,
            retries=attempt,
            created_at=created_at,
            acked_at=None,
        )
        return CommandResult(
            cmd_id=cmd.cmd_id,
            result=RESULT_SUPERSEDED,
            retries=attempt,
            latency_ms=latency_ms,
        )

    def handle_ack(self, ack: Ack) -> None:
        slot = self._in_flight.get(ack.node_id)
        if (
            slot is not None
            and not slot.superseded
            and slot.cmd_id == ack.cmd_id
            and not slot.future.done()
        ):
            slot.future.set_result(ack)
        else:
            # ACK từ lệnh gia hạn lease hoặc lệnh cũ đã bị thay thế: bỏ qua, chỉ ghi DEBUG
            log.debug(
                "Bo qua ACK khong khop in-flight: node=%s cmd_id=%d result=%s",
                ack.node_id, ack.cmd_id, ack.result,
            )

    async def run_ack_listener(self) -> None:
        while True:
            try:
                ack: Ack = await self._ack_q.get()
                self.handle_ack(ack)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Loi trong run_ack_listener")
