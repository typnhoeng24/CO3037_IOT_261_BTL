import asyncio
import logging
import time
from typing import Any, Callable

from app.bus import Bus
from app.dispatcher import Dispatcher
from app.models import Command, STATUS_OK, Telemetry
from app.storage import Storage

log = logging.getLogger("control_engine")


def evaluate(
    rule: dict[str, Any],
    value: float,
    on_t: float,
    off_t: float,
    current: bool | None,
) -> bool | None:
    """Hysteresis. Trả về trạng thái mong muốn, giữ nguyên nếu trong vùng chết."""
    if rule["direction"] == "above":
        if value > on_t:
            return True
        if value < off_t:
            return False
    else:  # below
        if value < on_t:
            return True
        if value > off_t:
            return False
    return current


class ControlEngine:
    def __init__(
        self,
        cfg: dict[str, Any],
        storage: Storage,
        bus: Bus,
        dispatcher: Dispatcher,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.rules: list[dict[str, Any]] = list(cfg.get("rules", []))
        self.defaults: dict[str, Any] = dict(cfg.get("defaults", {}))
        self.min_switch_interval_s: float = float(
            cfg.get("control", {}).get("min_switch_interval_s", 30)
        )
        self.storage = storage
        self.bus = bus
        self.dispatcher = dispatcher
        self._clock = clock
        self._last_switch: dict[tuple[str, int], float] = {}
        self._tel_q = self.bus.subscribe("telemetry")

    async def handle_telemetry(self, tel: Telemetry) -> None:
        for rule in self.rules:
            if rule.get("sensor_node") != tel.node_id:
                continue

            sensor_name = rule.get("sensor", "")
            value = getattr(tel, sensor_name, None)
            if value is None:
                continue

            target_node = str(rule["target_node"])
            target = int(rule["target"])

            mode = str(self.storage.get_cfg(target_node, "mode", self.defaults) or "auto")
            if mode != "auto":
                continue

            dev = self.storage.get_device(target_node)
            if not dev or not dev["online"]:
                continue

            on_t = self.storage.get_cfg(tel.node_id, rule["on_key"], self.defaults)
            off_t = self.storage.get_cfg(tel.node_id, rule["off_key"], self.defaults)
            if on_t is None or off_t is None:
                log.warning("Thieu nguong cho rule %s", rule.get("name"))
                continue

            state_row = self.storage.get_state(target_node, target)
            current = None if state_row is None else bool(state_row["value"])

            desired = evaluate(rule, float(value), float(on_t), float(off_t), current)
            if desired is None or desired == current:
                continue

            now_s = self._clock()
            key = (target_node, target)
            last_s = self._last_switch.get(key)
            if last_s is not None and (now_s - last_s) < self.min_switch_interval_s:
                log.debug(
                    "Bo qua rule %s: chua du min_switch_interval_s (%.1fs < %.1fs)",
                    rule.get("name"), now_s - last_s, self.min_switch_interval_s,
                )
                continue

            cmd = Command(
                node_id=target_node,
                target=target,
                value=1 if desired else 0,
                source="auto",
            )
            status = await self.dispatcher.send(cmd)
            if status == STATUS_OK:
                self._last_switch[key] = self._clock()
                log.info(
                    "Rule %s -> %s target=%d value=%d OK",
                    rule.get("name"), target_node, target, cmd.value,
                )
            else:
                log.warning(
                    "Rule %s -> %s target=%d value=%d that bai (status=%d)",
                    rule.get("name"), target_node, target, cmd.value, status,
                )

    async def run(self) -> None:
        while True:
            try:
                tel: Telemetry = await self._tel_q.get()
                await self.handle_telemetry(tel)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Loi trong ControlEngine")
