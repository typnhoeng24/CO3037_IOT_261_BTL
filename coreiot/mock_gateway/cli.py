"""Interactive CLI for the CoreIOT Mock Gateway test harness."""

from __future__ import annotations

import argparse
import json
import shlex
import sys
from typing import Sequence

from coreiot.mock_gateway.config import CONTROL_SHARED_KEYS, load_config
from coreiot.mock_gateway.mqtt_client import CoreIOTMockGateway

HELP_TEXT = """
Available commands:
  temp <val>                         Set node1 temperature (°C) immediately
  hum <val>                          Set node1 humidity (%) immediately
  backfill [min] [temp] [hum]        Send backfill telemetry (default: 5 40.0 90.0)
  local_cfg <key> <val>              Simulate local config change (mode, ctrl_t_on, ctrl_t_max, ctrl_hyst)
  offline                            Mark node1 offline (status=offline + disconnect)
  online                             Mark node1 online (connect + status=online)
  failsafe                           Set node_state=failsafe (fan_duty=50)
  ok                                 Set node_state=ok
  status                             Print node1 state and message counters
  help                               Show this help menu
  quit / exit                        Stop gateway and exit
""".strip()


def execute_command(gateway: CoreIOTMockGateway, line: str) -> bool:
    """Execute one CLI command line. Returns False if the CLI should exit."""
    stripped = line.strip()
    if not stripped:
        return True

    try:
        parts = shlex.split(stripped)
    except ValueError as exc:
        print(f"[ERR] Invalid command syntax: {exc}")
        return True

    cmd = parts[0].lower()
    args = parts[1:]

    if cmd in ("quit", "exit"):
        return False

    if cmd in ("help", "?"):
        print(HELP_TEXT)
        return True

    if cmd == "status":
        snapshot = gateway.get_status_snapshot()
        print(json.dumps(snapshot, indent=2))
        return True

    if cmd == "temp":
        if len(args) != 1:
            print("[ERR] Usage: temp <val>")
            return True
        try:
            value = float(args[0])
        except ValueError:
            print(f"[ERR] Invalid temperature value: {args[0]!r}")
            return True
        changed = gateway.set_temperature(value)
        print(
            f"[OK] temperature={value:.2f}°C, "
            f"fan_duty={gateway.controller.state.fan_duty}% "
            f"(changed_attrs={changed})"
        )
        return True

    if cmd == "hum":
        if len(args) != 1:
            print("[ERR] Usage: hum <val>")
            return True
        try:
            value = float(args[0])
        except ValueError:
            print(f"[ERR] Invalid humidity value: {args[0]!r}")
            return True
        gateway.set_humidity(value)
        print(f"[OK] humidity={value:.2f}%")
        return True

    if cmd == "backfill":
        if len(args) > 3:
            print("[ERR] Usage: backfill [minutes_ago] [temp] [hum]")
            return True
        try:
            minutes_ago = float(args[0]) if len(args) >= 1 else 5.0
            temperature = float(args[1]) if len(args) >= 2 else 40.0
            humidity = float(args[2]) if len(args) >= 3 else 90.0
        except ValueError:
            print("[ERR] backfill arguments must be numeric: backfill [minutes_ago] [temp] [hum]")
            return True
        payload = gateway.send_backfill(
            minutes_ago=minutes_ago,
            temperature=temperature,
            humidity=humidity,
        )
        print(
            f"[OK] Sent backfill ({minutes_ago:g}m ago, "
            f"temp={temperature:.2f}°C, hum={humidity:.2f}%): {json.dumps(payload)}"
        )
        return True

    if cmd == "local_cfg":
        if len(args) != 2:
            print(f"[ERR] Usage: local_cfg <key> <val>  (keys: {', '.join(CONTROL_SHARED_KEYS)})")
            return True
        key, raw_val = args[0], args[1]
        try:
            changed = gateway.apply_local_config(key, raw_val)
        except ValueError as exc:
            print(f"[ERR] {exc}")
            return True
        if changed:
            print(f"[OK] Applied local config {key}={raw_val} -> published {changed}")
        else:
            print(f"[OK] Value unchanged for {key}={raw_val} (no attributes published)")
        return True

    if cmd == "offline":
        changed = gateway.set_child_offline()
        print(f"[OK] {gateway.config.child_device} set to offline ({changed})")
        return True

    if cmd == "online":
        changed = gateway.set_child_online()
        print(f"[OK] {gateway.config.child_device} set to online ({changed})")
        return True

    if cmd == "failsafe":
        changed = gateway.set_node_state("failsafe")
        print(
            f"[OK] node_state=failsafe, fan_duty={gateway.controller.state.fan_duty}% "
            f"(changed_attrs={changed})"
        )
        return True

    if cmd == "ok":
        changed = gateway.set_node_state("ok")
        print(
            f"[OK] node_state=ok, fan_duty={gateway.controller.state.fan_duty}% "
            f"(changed_attrs={changed})"
        )
        return True

    print(f"[ERR] Unknown command: {cmd!r}. Type 'help' for available commands.")
    return True


def build_arg_parser() -> argparse.ArgumentParser:
    """Create the CLI argument parser."""
    parser = argparse.ArgumentParser(
        prog="python -m coreiot.mock_gateway.cli",
        description="Interactive CoreIOT Mock Gateway CLI for testing T11, T12, and T13.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Run without connecting to CoreIOT broker; print MQTT JSON payloads to stdout.",
    )
    parser.add_argument(
        "--env",
        default=None,
        help="Optional path to a .env file (default: coreiot/mock_gateway/.env).",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Entry point for the Mock Gateway interactive CLI."""
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    config = load_config(env_path=args.env)
    gateway = CoreIOTMockGateway(config=config, dry_run=args.dry_run)

    try:
        gateway.start()
    except ValueError as exc:
        print(f"[ERR] {exc}", file=sys.stderr)
        return 1
    except Exception as exc:
        print(f"[ERR] Failed to start Mock Gateway: {exc}", file=sys.stderr)
        return 1

    print(
        f"CoreIOT Mock Gateway running "
        f"({'DRY-RUN' if args.dry_run else f'{config.host}:{config.port}'}) "
        f"| gateway={config.gateway_device} | child={config.child_device}"
    )
    print("Type 'help' for commands, 'quit' to exit.")

    is_tty = sys.stdin.isatty()
    try:
        while True:
            try:
                line = input("mock-gw> ") if is_tty else sys.stdin.readline()
            except EOFError:
                break
            if not is_tty and line == "":
                break
            if not execute_command(gateway, line):
                break
    except KeyboardInterrupt:
        print("\n[INFO] Interrupted by user.")
    finally:
        gateway.stop()
        print("[INFO] Mock Gateway stopped.")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
