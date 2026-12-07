import asyncio
import logging
import time
from typing import Any, Callable

from app.bus import Bus
from app.dispatcher import Dispatcher
from app.models import Command, CommandResult, NodeStatus, STATE_OK, Telemetry
from app.storage import Storage

log = logging.getLogger("control_engine")


def compute_fan_duty(
    temp: float,
    t_on: float,
    t_max: float,
    hyst: float,
    current_duty: int | None,
    min_duty: int = 50,
    step: int = 5,
) -> int:
    """Tính mức quạt PWM 0-100% theo mục 2.5:

    - Đang tắt (0%): bật khi temp >= t_on.
    - Đang chạy (>0%): tắt về 0% khi temp <= t_on - hyst.
    - Khi chạy: nội suy tuyến tính từ min_duty (tại t_on) lên 100% (tại t_max),
      làm tròn theo bước `step` (mặc định 5%).
    """
    min_d = max(1, min(100, int(min_duty)))
    st = max(1, int(step))
    was_on = current_duty is not None and current_duty > 0
    t_off = t_on - max(0.0, hyst)

    if was_on:
        if temp <= t_off:
            return 0
    else:
        if temp < t_on:
            return 0

    if temp <= t_on:
        return min_d
    if t_max <= t_on or temp >= t_max:
        return 100

    ratio = (temp - t_on) / (t_max - t_on)
    raw = min_d + ratio * (100 - min_d)
    rounded = int(round(raw / st) * st)
    return max(min_d, min(100, rounded))


class ControlEngine:
    """Điều khiển quạt PWM (0-100%) + vòng gia hạn lease mỗi 2 s theo contract v0.3."""

    def __init__(
        self,
        cfg: dict[str, Any],
        storage: Storage,
        bus: Bus,
        dispatcher: Dispatcher,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        ctrl_cfg = cfg.get("control", {})
        self.lease_interval_s: float = float(ctrl_cfg.get("lease_interval_s", 2.0))
        self.ttl_s: int = int(ctrl_cfg.get("ttl_s", 6))
        self.min_duty: int = int(ctrl_cfg.get("min_duty", 50))
        self.duty_step: int = int(ctrl_cfg.get("duty_step", 5))
        self.primary_target: int = int(ctrl_cfg.get("primary_target", 1))
        self.defaults: dict[str, Any] = dict(cfg.get("defaults", {}))

        self.storage = storage
        self.bus = bus
        self.dispatcher = dispatcher
        self._clock = clock

        self._desired_duty: dict[tuple[str, int], int] = {}
        self._last_cmd_ts: dict[str, float] = {}
        self._tel_q = self.bus.subscribe("telemetry")
        self._status_q = self.bus.subscribe("node_status")

    def _get_mode(self, node_id: str) -> str:
        return str(self.storage.get_cfg(node_id, "mode", self.defaults) or "auto")

    def _get_manual_duty(self, node_id: str, target: int) -> int:
        raw = self.storage.get_config(f"{node_id}:manual_target_{target}")
        if raw is not None:
            try:
                return max(0, min(100, int(float(raw))))
            except ValueError:
                pass
        if (node_id, target) in self._desired_duty:
            return self._desired_duty[(node_id, target)]
        st = self.storage.get_state(node_id, target)
        if st is not None:
            return max(0, min(100, int(st["value"])))
        return 0

    def _compute_auto_duty(self, node_id: str, temp: float, target: int) -> int:
        t_on = float(self.storage.get_cfg(node_id, "ctrl_t_on", self.defaults) or 28.0)
        t_max = float(self.storage.get_cfg(node_id, "ctrl_t_max", self.defaults) or 34.0)
        hyst = float(self.storage.get_cfg(node_id, "ctrl_hyst", self.defaults) or 1.0)
        prev = self._desired_duty.get((node_id, target))
        return compute_fan_duty(
            temp=temp,
            t_on=t_on,
            t_max=t_max,
            hyst=hyst,
            current_duty=prev,
            min_duty=self.min_duty,
            step=self.duty_step,
        )

    def notify_command_sent(self, node_id: str, target: int, value: int) -> None:
        """Gọi khi manual/RPC gửi lệnh để cập nhật setpoint và reset chu kỳ gia hạn lease."""
        self._desired_duty[(node_id, target)] = max(0, min(100, int(value)))
        self._last_cmd_ts[node_id] = self._clock()

    async def handle_telemetry(self, tel: Telemetry) -> None:
        node_id = tel.node_id
        target = self.primary_target
        dev = self.storage.get_device(node_id)
        if not dev or not dev["online"]:
            return

        mode = self._get_mode(node_id)
        if mode == "auto":
            desired = self._compute_auto_duty(node_id, float(tel.temperature), target)
            self._desired_duty[(node_id, target)] = desired
            need_send = (desired != tel.applied_value) or (tel.state != STATE_OK)
            if not need_send:
                return

            cmd = Command(
                node_id=node_id,
                target=target,
                value=desired,
                source="auto",
                ttl_s=self.ttl_s,
                wait_ack=True,
            )
            self._last_cmd_ts[node_id] = self._clock()
            res: CommandResult = await self.dispatcher.send(cmd)
            self._last_cmd_ts[node_id] = self._clock()
            if res.success:
                log.info(
                    "Auto %s target=%d -> %d%% OK (applied=%s%%, state=%s)",
                    node_id, target, desired, res.applied_value, res.state,
                )
            else:
                log.warning(
                    "Auto %s target=%d -> %d%% ket qua=%s",
                    node_id, target, desired, res.result,
                )
        else:
            # Chế độ manual: nếu node rơi vào failsafe hoặc sai mức đặt thì đồng bộ lại ngay
            desired = self._get_manual_duty(node_id, target)
            self._desired_duty[(node_id, target)] = desired
            if tel.state != STATE_OK or tel.applied_value != desired:
                cmd = Command(
                    node_id=node_id,
                    target=target,
                    value=desired,
                    source="manual",
                    ttl_s=self.ttl_s,
                    wait_ack=True,
                )
                self._last_cmd_ts[node_id] = self._clock()
                await self.dispatcher.send(cmd)
                self._last_cmd_ts[node_id] = self._clock()

    async def handle_node_status(self, ev: NodeStatus) -> None:
        if not ev.online:
            return
        # Tránh bắn trùng nếu telemetry vừa kích hoạt gửi lệnh trong 0.5 s gần đây
        if (self._clock() - self._last_cmd_ts.get(ev.node_id, -1e9)) < 0.5:
            return
        await self.sync_node_now(ev.node_id)

    async def sync_node_now(self, node_id: str) -> CommandResult | None:
        """Tính lại và gửi lệnh đồng bộ ngay (khi chuyển về auto, đổi ngưỡng, hoặc node online lại)."""
        dev = self.storage.get_device(node_id)
        if not dev or not dev["online"]:
            return None

        target = self.primary_target
        mode = self._get_mode(node_id)
        if mode == "auto":
            latest = self.storage.get_latest_telemetry(node_id)
            if latest is not None and latest.get("temperature") is not None:
                desired = self._compute_auto_duty(
                    node_id, float(latest["temperature"]), target
                )
            else:
                desired = self._desired_duty.get((node_id, target), 0)
            source = "auto"
        else:
            desired = self._get_manual_duty(node_id, target)
            source = "manual"

        self._desired_duty[(node_id, target)] = desired
        self._last_cmd_ts[node_id] = self._clock()
        cmd = Command(
            node_id=node_id,
            target=target,
            value=desired,
            source=source,
            ttl_s=self.ttl_s,
            wait_ack=True,
        )
        res = await self.dispatcher.send(cmd)
        self._last_cmd_ts[node_id] = self._clock()
        return res

    async def tick_lease_once(self) -> int:
        """Thực hiện 1 lượt kiểm tra & gửi lệnh gia hạn lease cho các node đang online."""
        sent = 0
        now_s = self._clock()
        target = self.primary_target

        for dev in self.storage.list_devices():
            if not dev["online"]:
                continue
            node_id = str(dev["node_id"])
            if self.dispatcher.has_in_flight(node_id):
                continue
            last_s = self._last_cmd_ts.get(node_id)
            if last_s is not None and (now_s - last_s) < self.lease_interval_s:
                continue

            mode = self._get_mode(node_id)
            if mode == "manual":
                value = self._get_manual_duty(node_id, target)
            else:
                if (node_id, target) in self._desired_duty:
                    value = self._desired_duty[(node_id, target)]
                else:
                    latest = self.storage.get_latest_telemetry(node_id)
                    if latest is not None and latest.get("temperature") is not None:
                        value = self._compute_auto_duty(
                            node_id, float(latest["temperature"]), target
                        )
                    else:
                        st = self.storage.get_state(node_id, target)
                        value = int(st["value"]) if st is not None else 0
                    self._desired_duty[(node_id, target)] = value

            cmd = Command(
                node_id=node_id,
                target=target,
                value=value,
                source="lease",
                ttl_s=self.ttl_s,
                wait_ack=False,
            )
            self._last_cmd_ts[node_id] = now_s
            await self.dispatcher.send(cmd)
            sent += 1

        return sent

    async def _telemetry_loop(self) -> None:
        while True:
            try:
                tel: Telemetry = await self._tel_q.get()
                await self.handle_telemetry(tel)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Loi trong ControlEngine._telemetry_loop")

    async def _status_loop(self) -> None:
        while True:
            try:
                ev: NodeStatus = await self._status_q.get()
                await self.handle_node_status(ev)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Loi trong ControlEngine._status_loop")

    async def _lease_loop(self) -> None:
        poll_s = min(0.5, max(0.1, self.lease_interval_s / 4.0))
        while True:
            try:
                await self.tick_lease_once()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Loi trong ControlEngine._lease_loop")
            await asyncio.sleep(poll_s)

    async def run(self) -> None:
        await asyncio.gather(
            self._telemetry_loop(),
            self._status_loop(),
            self._lease_loop(),
        )
