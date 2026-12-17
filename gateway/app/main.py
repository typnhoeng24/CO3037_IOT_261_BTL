import argparse
import asyncio
import logging
import signal
from typing import Any

import uvicorn
import yaml

from app.api import create_app
from app.config import resolve_config_path
from app.runtime import GatewayRuntime

log = logging.getLogger("gateway")


def _parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="IoT Gateway (ThingsBoard local + CoreIOT + Web Local)")
    p.add_argument("--config", default=None, help="Đường dẫn tới config.yaml")
    p.add_argument("--log-level", default="INFO", help="DEBUG | INFO | WARNING | ERROR")
    p.add_argument("--no-web", action="store_true", help="Tắt giao diện web local")
    return p.parse_args()


async def run_gateway(config_path: str | None = None, enable_web: bool = True) -> None:
    read_path, save_path = resolve_config_path(config_path)
    cfg: dict[str, Any] = yaml.safe_load(read_path.read_text(encoding="utf-8")) or {}
    loop = asyncio.get_running_loop()

    runtime = GatewayRuntime(cfg=cfg, save_path=save_path, loop=loop, connect_brokers=True)
    runtime.start()

    api_cfg = cfg.get("api", {})
    web_enabled = enable_web and bool(api_cfg.get("enabled", True))
    server: uvicorn.Server | None = None
    server_task: asyncio.Task[Any] | None = None

    if web_enabled:
        host = str(api_cfg.get("host", "0.0.0.0"))
        port = int(api_cfg.get("port", 8000))
        app = create_app(runtime)
        uv_cfg = uvicorn.Config(
            app,
            host=host,
            port=port,
            log_level="warning",
            loop="none",
        )
        server = uvicorn.Server(uv_cfg)
        server.install_signal_handlers = lambda: None  # để main.py quản lý tín hiệu dừng
        server_task = asyncio.create_task(server.serve(), name="web_api")
        log.info("Web local dang chay tai http://127.0.0.1:%d", port)

    log.info(
        "Gateway da khoi dong: broker=%s:%s, clouds=%s, nodes=%s",
        cfg.get("mqtt_local", {}).get("host", "127.0.0.1"),
        cfg.get("mqtt_local", {}).get("port", 1883),
        [t.name for t in runtime.cloud_targets],
        [str(n["node_id"]) for n in cfg.get("nodes", [])],
    )

    stop_event = asyncio.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop_event.set)
        except NotImplementedError:
            pass

    try:
        await stop_event.wait()
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass
    finally:
        log.info("Dang dung gateway...")
        if server is not None:
            server.should_exit = True
        if server_task is not None:
            await asyncio.gather(server_task, return_exceptions=True)
        await runtime.stop()
        log.info("Gateway da dung")


def main() -> None:
    args = _parse_args()
    logging.basicConfig(
        level=getattr(logging, args.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    try:
        asyncio.run(run_gateway(args.config, enable_web=not args.no_web))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
