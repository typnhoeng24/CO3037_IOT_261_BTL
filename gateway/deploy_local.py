#!/usr/bin/env python3
"""Script tương tác hỗ trợ tự triển khai IoT Gateway trên máy cá nhân.

Chạy từ thư mục gốc repo hoặc thư mục gateway/:
    python gateway/deploy_local.py
    python deploy_local.py
    python deploy_local.py --start-only     # Chạy lại nhanh theo cấu hình đã lưu
    python deploy_local.py --setup-only     # Chỉ cài đặt & tạo cấu hình, chưa chạy
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import platform
import secrets
import shutil
import signal
import socket
import string
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

MIN_PYTHON = (3, 11)
IS_WINDOWS = os.name == "nt"


# =============================================================================
# Tiện ích hiển thị & nhập liệu
# =============================================================================

def _configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def banner(title: str) -> None:
    line = "=" * 68
    print(f"\n{line}\n  {title}\n{line}")


def step_header(index: int, total: int, title: str) -> None:
    print(f"\n[{index}/{total}] {title}")
    print("-" * 68)


def info(msg: str) -> None:
    print(f"  [i] {msg}")


def ok(msg: str) -> None:
    print(f"  [OK] {msg}")


def warn(msg: str) -> None:
    print(f"  [!] {msg}")


def err(msg: str) -> None:
    print(f"  [X] {msg}", file=sys.stderr)


def prompt_text(
    label: str,
    default: str = "",
    *,
    allow_empty: bool = False,
    validator: Any = None,
) -> str:
    suffix = f" [{default}]" if default != "" else ""
    while True:
        raw = input(f"  > {label}{suffix}: ").strip()
        val = raw if raw != "" else default
        if not val and not allow_empty:
            warn("Giá trị không được để trống. Vui lòng nhập lại.")
            continue
        if validator is not None:
            msg = validator(val)
            if msg:
                warn(msg)
                continue
        return val


def prompt_int(
    label: str,
    default: int,
    *,
    min_val: int = 1,
    max_val: int = 65535,
) -> int:
    while True:
        raw = input(f"  > {label} [{default}]: ").strip()
        if raw == "":
            return default
        try:
            val = int(raw)
        except ValueError:
            warn("Vui lòng nhập một số nguyên hợp lệ.")
            continue
        if not (min_val <= val <= max_val):
            warn(f"Giá trị phải nằm trong khoảng {min_val}..{max_val}.")
            continue
        return val


def prompt_float(
    label: str,
    default: float,
    *,
    min_val: float = -100.0,
    max_val: float = 200.0,
) -> float:
    while True:
        raw = input(f"  > {label} [{default}]: ").strip()
        if raw == "":
            return default
        try:
            val = float(raw)
        except ValueError:
            warn("Vui lòng nhập một số hợp lệ.")
            continue
        if not (min_val <= val <= max_val):
            warn(f"Giá trị phải nằm trong khoảng {min_val}..{max_val}.")
            continue
        return val


def prompt_yes_no(label: str, default: bool = True) -> bool:
    hint = "Y/n" if default else "y/N"
    while True:
        raw = input(f"  > {label} [{hint}]: ").strip().lower()
        if raw == "":
            return default
        if raw in ("y", "yes", "co", "có", "1"):
            return True
        if raw in ("n", "no", "khong", "không", "0"):
            return False
        warn("Vui lòng nhập 'y' (có) hoặc 'n' (không).")


def prompt_choice(label: str, options: list[tuple[str, str]], default: int = 1) -> str:
    print(f"  {label}")
    for idx, (_, desc) in enumerate(options, start=1):
        marker = " (mặc định)" if idx == default else ""
        print(f"    {idx}) {desc}{marker}")
    while True:
        raw = input(f"  > Chọn [1-{len(options)}] (mặc định {default}): ").strip()
        if raw == "":
            return options[default - 1][0]
        if raw.isdigit():
            idx = int(raw)
            if 1 <= idx <= len(options):
                return options[idx - 1][0]
        warn(f"Vui lòng nhập số từ 1 đến {len(options)}.")


def _read_secret(prompt_str: str) -> str:
    if sys.stdin.isatty():
        return getpass.getpass(prompt_str)
    # Fallback cho môi trường không có TTY (pipe / IDE terminal cũ)
    return input(prompt_str)


def generate_password(length: int = 14) -> str:
    alphabet = string.ascii_letters + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(length))


def prompt_password(
    label: str,
    *,
    confirm: bool = True,
    allow_empty: bool = False,
    allow_auto: bool = False,
) -> str:
    extra = " (gõ 'auto' để tự sinh mật khẩu)" if allow_auto else ""
    while True:
        pw = _read_secret(f"  > {label}{extra}: ")
        if allow_auto and pw.strip().lower() == "auto":
            generated = generate_password()
            info(f"Đã tạo mật khẩu ngẫu nhiên: {generated}")
            return generated
        if not pw:
            if allow_empty:
                return ""
            warn("Mật khẩu không được để trống.")
            continue
        if any(ch in pw for ch in ("\r", "\n")):
            warn("Mật khẩu không được chứa ký tự xuống dòng.")
            continue
        if confirm:
            pw2 = _read_secret("  > Nhập lại mật khẩu để xác nhận: ")
            if pw != pw2:
                warn("Mật khẩu xác nhận không khớp. Vui lòng nhập lại.")
                continue
        return pw


def _validate_mqtt_username(val: str) -> str | None:
    if any(ch.isspace() or ch == ":" for ch in val):
        return "Username MQTT không được chứa khoảng trắng hoặc dấu ':'."
    return None


# =============================================================================
# Tiện ích hệ thống, mạng & Mosquitto
# =============================================================================

def detect_lan_ip() -> str:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
            if ip and not ip.startswith("127."):
                return ip
    except OSError:
        pass
    try:
        ip = socket.gethostbyname(socket.gethostname())
        if ip and not ip.startswith("127."):
            return ip
    except OSError:
        pass
    return "127.0.0.1"


def is_tcp_port_open(host: str, port: int, timeout: float = 0.6) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def find_mosquitto_binaries() -> tuple[Path | None, Path | None]:
    """Tìm mosquitto và mosquitto_passwd trong PATH và các thư mục cài phổ biến."""
    mosq = shutil.which("mosquitto")
    passwd = shutil.which("mosquitto_passwd")

    mosq_path = Path(mosq) if mosq else None
    passwd_path = Path(passwd) if passwd else None

    search_dirs: list[Path] = []
    if IS_WINDOWS:
        for env_key in ("ProgramFiles", "ProgramFiles(x86)"):
            base = os.environ.get(env_key)
            if base:
                search_dirs.append(Path(base) / "mosquitto")
                search_dirs.append(Path(base) / "Mosquitto")
        search_dirs.extend([Path(r"C:\Program Files\mosquitto"), Path(r"C:\mosquitto")])
    else:
        search_dirs.extend([
            Path("/usr/sbin"),
            Path("/usr/bin"),
            Path("/usr/local/sbin"),
            Path("/usr/local/bin"),
            Path("/opt/homebrew/sbin"),
            Path("/opt/homebrew/bin"),
        ])

    exe = ".exe" if IS_WINDOWS else ""
    for d in search_dirs:
        if mosq_path is None:
            cand = d / f"mosquitto{exe}"
            if cand.is_file():
                mosq_path = cand
        if passwd_path is None:
            cand = d / f"mosquitto_passwd{exe}"
            if cand.is_file():
                passwd_path = cand

    return mosq_path, passwd_path


def print_mosquitto_install_help() -> None:
    system = platform.system()
    print()
    warn("Chưa tìm thấy Mosquitto trên máy này. Hướng dẫn cài đặt nhanh:")
    if system == "Windows":
        print("    1. Tải bản cài đặt từ: https://mosquitto.org/download/")
        print("    2. Cài đặt (mặc định vào C:\\Program Files\\mosquitto).")
        print("    3. Dừng service hệ thống 'Mosquitto Broker' (Services -> Stop, Manual)")
        print("       để không chiếm cổng 1883.")
    elif system == "Darwin":
        print("    brew install mosquitto")
    else:
        print("    sudo apt update && sudo apt install -y mosquitto mosquitto-clients")
        print("    sudo systemctl disable --now mosquitto")
    print()


def print_stop_mosquitto_service_help(port: int) -> None:
    system = platform.system()
    warn(f"Cổng {port} trên máy này đang có dịch vụ lắng nghe (thường là service Mosquitto hệ thống).")
    if system == "Windows":
        print("    Để dừng service Mosquitto hệ thống (mở PowerShell với quyền Administrator):")
        print("      Stop-Service mosquitto")
        print("      Set-Service mosquitto -StartupType Manual")
    elif system == "Darwin":
        print("    Để dừng service Mosquitto hệ thống:")
        print("      brew services stop mosquitto")
    else:
        print("    Để dừng service Mosquitto hệ thống:")
        print("      sudo systemctl disable --now mosquitto")


def print_firewall_help(broker_mode: str, broker_port: int, web_enabled: bool, web_port: int) -> None:
    ports: list[tuple[int, str]] = []
    if broker_mode == "local":
        ports.append((broker_port, "MQTT Broker cho ESP#2 Hub"))
    if web_enabled:
        ports.append((web_port, "Web Local Gateway"))
    if not ports:
        return

    system = platform.system()
    info("Lưu ý Firewall (nếu ESP#2 Hub hoặc điện thoại trong LAN không kết nối được):")
    if system == "Windows":
        print("    Chạy PowerShell với quyền Administrator:")
        for p, desc in ports:
            rule = f"IoTGateway-TCP-{p}"
            print(
                f'      New-NetFirewallRule -DisplayName "{rule}" '
                f"-Direction Inbound -Protocol TCP -LocalPort {p} -Action Allow  # {desc}"
            )
    elif system == "Linux":
        for p, desc in ports:
            print(f"      sudo ufw allow {p}/tcp  # {desc}")


# =============================================================================
# Quản lý Python venv & YAML config
# =============================================================================

def venv_python_path(gateway_dir: Path) -> Path:
    if IS_WINDOWS:
        return gateway_dir / ".venv" / "Scripts" / "python.exe"
    return gateway_dir / ".venv" / "bin" / "python"


def ensure_venv_and_deps(gateway_dir: Path, *, skip_install: bool = False) -> Path:
    vpy = venv_python_path(gateway_dir)
    if not vpy.is_file():
        info(f"Đang tạo môi trường ảo Python tại {gateway_dir / '.venv'} ...")
        subprocess.run([sys.executable, "-m", "venv", str(gateway_dir / ".venv")], check=True)
        ok("Đã tạo xong .venv")
    else:
        ok(f"Đã tìm thấy môi trường ảo: {vpy}")

    if skip_install:
        info("Bỏ qua cài thư viện (--skip-install).")
        return vpy

    req_file = gateway_dir / "requirements.txt"
    if not req_file.is_file():
        raise FileNotFoundError(f"Không tìm thấy {req_file}")

    # Kiểm tra nhanh các gói cốt lõi đã có sẵn chưa
    check = subprocess.run(
        [str(vpy), "-c", "import yaml, paho.mqtt.client, fastapi, uvicorn"],
        capture_output=True,
        text=True,
    )
    if check.returncode == 0:
        ok("Các thư viện cốt lõi trong .venv đã được cài đặt.")
        if not prompt_yes_no("Cài lại / đồng bộ lại packages từ requirements.txt?", default=False):
            return vpy

    info("Đang cài đặt thư viện từ requirements.txt ...")
    subprocess.run(
        [str(vpy), "-m", "pip", "install", "-r", str(req_file)],
        cwd=str(gateway_dir),
        check=True,
    )
    ok("Đã cài xong thư viện Python.")
    return vpy


def load_yaml_via_venv(vpy: Path, yaml_path: Path) -> dict[str, Any]:
    code = (
        "import json, sys, pathlib, yaml; "
        "p = pathlib.Path(sys.argv[1]); "
        "data = yaml.safe_load(p.read_text(encoding='utf-8')) or {}; "
        "print(json.dumps(data, ensure_ascii=False))"
    )
    res = subprocess.run(
        [str(vpy), "-c", code, str(yaml_path)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return json.loads(res.stdout)


def save_yaml_via_venv(vpy: Path, yaml_path: Path, data: dict[str, Any]) -> None:
    """Ghi YAML qua stdin để mật khẩu/token không xuất hiện trong tham số dòng lệnh."""
    code = (
        "import json, sys, pathlib, yaml; "
        "p = pathlib.Path(sys.argv[1]); "
        "data = json.load(sys.stdin); "
        "p.parent.mkdir(parents=True, exist_ok=True); "
        "p.write_text(yaml.safe_dump(data, sort_keys=False, allow_unicode=True), encoding='utf-8')"
    )
    subprocess.run(
        [str(vpy), "-c", code, str(yaml_path)],
        input=json.dumps(data, ensure_ascii=False),
        text=True,
        encoding="utf-8",
        check=True,
    )


# =============================================================================
# Cấu hình Mosquitto local & External broker
# =============================================================================

def _is_real_secret(value: Any) -> bool:
    if value is None:
        return False
    text = str(value).strip()
    return text != "" and text.upper() != "CHANGE_ME"


def _read_passwd_usernames(passwd_file: Path) -> list[str]:
    if not passwd_file.is_file():
        return []
    users: list[str] = []
    try:
        for line in passwd_file.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or ":" not in line:
                continue
            uname = line.split(":", 1)[0].strip()
            if uname:
                users.append(uname)
    except OSError:
        return []
    return users


def create_mosquitto_passwd_file(
    passwd_bin: Path,
    passwd_file: Path,
    accounts: list[tuple[str, str]],
    *,
    append: bool = False,
) -> None:
    passwd_file.parent.mkdir(parents=True, exist_ok=True)
    for idx, (username, password) in enumerate(accounts):
        cmd = [str(passwd_bin)]
        if idx == 0 and not (append and passwd_file.is_file()):
            cmd.append("-c")
        cmd.extend(["-b", str(passwd_file), username, password])
        res = subprocess.run(cmd, capture_output=True, text=True)
        if res.returncode != 0:
            detail = (res.stderr or res.stdout or "").strip()
            raise RuntimeError(f"mosquitto_passwd thất bại cho tài khoản '{username}': {detail}")

    if not IS_WINDOWS:
        try:
            os.chmod(passwd_file, 0o600)
        except OSError:
            pass


def write_mosquitto_local_conf(
    conf_path: Path,
    port: int,
    allow_anonymous: bool,
    passwd_rel_path: str = "deploy/passwd",
) -> None:
    conf_path.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        "# Tự động sinh bởi gateway/deploy_local.py (không commit file này)",
        f"listener {port} 0.0.0.0",
        f"allow_anonymous {'true' if allow_anonymous else 'false'}",
    ]
    if not allow_anonymous:
        lines.append(f"password_file {passwd_rel_path}")
    lines.append("persistence false")
    conf_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def configure_mqtt_broker(
    gateway_dir: Path,
    existing_mqtt: dict[str, Any],
    prev_state: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Prompt lựa chọn broker cục bộ hoặc broker ngoài.

    Trả về dict chứa:
      - broker_mode: 'local' | 'external'
      - mqtt_local: dict để ghi vào config.yaml
      - mosquitto_bin: str | None
      - mosquitto_conf: str | None (relative to gateway_dir)
      - allow_anonymous: bool
      - hub_username: str
      - hub_password: str (chỉ giữ trong RAM phiên hiện tại, không lưu vào deploy_state.json)
    """
    default_broker_idx = 2 if (prev_state and prev_state.get("broker_mode") == "external") else 1
    choice = prompt_choice(
        "Bạn muốn dùng MQTT Broker theo cách nào?",
        [
            ("local", "Tự chạy Mosquitto MQTT Broker ngay trên máy này (Khuyên dùng)"),
            ("external", "Kết nối tới MQTT Broker ngoài (máy khác / server / Docker đã chạy sẵn)"),
        ],
        default=default_broker_idx,
    )

    if choice == "local":
        mosq_bin, passwd_bin = find_mosquitto_binaries()
        while mosq_bin is None or passwd_bin is None:
            print_mosquitto_install_help()
            action = prompt_choice(
                "Chọn bước tiếp theo:",
                [
                    ("retry", "Tôi vừa cài xong Mosquitto, kiểm tra lại"),
                    ("custom", "Nhập thủ công đường dẫn thư mục cài Mosquitto"),
                    ("external", "Chuyển sang dùng MQTT Broker ngoài"),
                ],
                default=1,
            )
            if action == "retry":
                mosq_bin, passwd_bin = find_mosquitto_binaries()
            elif action == "custom":
                custom_dir = Path(prompt_text("Đường dẫn thư mục chứa mosquitto"))
                exe = ".exe" if IS_WINDOWS else ""
                cand_m = custom_dir / f"mosquitto{exe}"
                cand_p = custom_dir / f"mosquitto_passwd{exe}"
                if cand_m.is_file() and cand_p.is_file():
                    mosq_bin, passwd_bin = cand_m, cand_p
                else:
                    warn(f"Không tìm thấy mosquitto{exe} và mosquitto_passwd{exe} trong {custom_dir}")
            else:
                choice = "external"
                break

    if choice == "local":
        assert mosq_bin is not None and passwd_bin is not None
        ok(f"Tìm thấy Mosquitto: {mosq_bin}")

        default_port = int(existing_mqtt.get("port", 1883))
        while True:
            port = prompt_int("Cổng (port) cho Mosquitto Broker cục bộ", default_port)
            if is_tcp_port_open("127.0.0.1", port):
                print_stop_mosquitto_service_help(port)
                port_action = prompt_choice(
                    "Xử lý xung đột cổng:",
                    [
                        ("recheck", "Tôi đã dừng service cũ, kiểm tra lại cổng"),
                        ("change", "Đổi sang cổng khác (ví dụ 1885)"),
                        ("external", "Dùng luôn broker đang chạy ở cổng này (chế độ broker ngoài)"),
                    ],
                    default=1,
                )
                if port_action == "recheck":
                    continue
                if port_action == "change":
                    default_port = 1885 if port == 1883 else port + 1
                    continue
                choice = "external"
                existing_mqtt = dict(existing_mqtt)
                existing_mqtt["host"] = "127.0.0.1"
                existing_mqtt["port"] = port
                break
            break

    if choice == "local":
        assert mosq_bin is not None and passwd_bin is not None
        auth_mode = prompt_choice(
            "Chế độ xác thực cho Mosquitto Broker cục bộ:",
            [
                ("auth", "Bắt buộc username / password (Khuyên dùng, tạo file deploy/passwd)"),
                ("anon", "Cho phép kết nối ẩn danh allow_anonymous (chỉ nên dùng test nhanh)"),
            ],
            default=1,
        )

        if auth_mode == "auth":
            passwd_file = gateway_dir / "deploy" / "passwd"
            existing_users = _read_passwd_usernames(passwd_file)
            existing_gw_user = str(existing_mqtt.get("username") or "").strip()
            existing_gw_pass = str(existing_mqtt.get("password") or "")
            can_reuse_passwd = (
                bool(existing_users)
                and existing_gw_user in existing_users
                and _is_real_secret(existing_gw_pass)
            )

            passwd_action = "recreate"
            if can_reuse_passwd:
                info(
                    f"Phát hiện file mật khẩu hiện có: {passwd_file} "
                    f"(tài khoản: {', '.join(existing_users)})"
                )
                passwd_action = prompt_choice(
                    "Bạn muốn xử lý file deploy/passwd hiện có như thế nào?",
                    [
                        ("keep", "Giữ nguyên các tài khoản & mật khẩu hiện có (không ảnh hưởng ESP#2 Hub)"),
                        ("append", "Giữ tài khoản cũ và thêm tài khoản phụ mới"),
                        ("recreate", "Tạo mới lại toàn bộ tài khoản (ghi đè deploy/passwd)"),
                    ],
                    default=1,
                )

            if passwd_action in ("keep", "append"):
                gw_user = existing_gw_user
                gw_pass = existing_gw_pass
                prev_hub = str((prev_state or {}).get("hub_username") or "").strip()
                if prev_hub and prev_hub in existing_users:
                    hub_user = prev_hub
                else:
                    hub_user = next((u for u in existing_users if u != gw_user), gw_user)
                hub_pass = ""

                if passwd_action == "append":
                    added: list[tuple[str, str]] = []
                    while True:
                        extra_user = prompt_text("Username mới cần thêm", validator=_validate_mqtt_username)
                        if extra_user in existing_users or any(u == extra_user for u, _ in added):
                            warn(f"Username '{extra_user}' đã tồn tại.")
                            if not prompt_yes_no("Nhập username khác?", default=True):
                                break
                            continue
                        extra_pass = prompt_password(
                            f"Mật khẩu cho '{extra_user}'", confirm=True, allow_auto=True
                        )
                        added.append((extra_user, extra_pass))
                        if not prompt_yes_no("Thêm tài khoản khác nữa?", default=False):
                            break
                    if added:
                        create_mosquitto_passwd_file(passwd_bin, passwd_file, added, append=True)
                        ok(f"Đã thêm {len(added)} tài khoản mới vào {passwd_file}")
                else:
                    ok(f"Giữ nguyên file mật khẩu hiện có: {passwd_file}")
                allow_anonymous = False
            else:
                info("Sẽ tạo 2 tài khoản riêng theo mqtt_contract: 1 cho Gateway, 1 cho ESP#2 Hub.")
                gw_user = prompt_text(
                    "Username cho Gateway",
                    default=existing_gw_user or "gateway",
                    validator=_validate_mqtt_username,
                )
                gw_pass = prompt_password(
                    f"Mật khẩu cho tài khoản '{gw_user}'",
                    confirm=True,
                    allow_auto=True,
                )

                default_hub_user = "hub" if gw_user != "hub" else "esp_hub"
                while True:
                    hub_user = prompt_text(
                        "Username cho ESP#2 Hub (hoặc fake_node)",
                        default=default_hub_user,
                        validator=_validate_mqtt_username,
                    )
                    if hub_user == gw_user:
                        warn("Nên đặt username của Hub khác với username của Gateway.")
                        if prompt_yes_no("Vẫn muốn dùng chung 1 tài khoản cho cả hai?", default=False):
                            hub_pass = gw_pass
                            break
                        continue
                    hub_pass = prompt_password(
                        f"Mật khẩu cho tài khoản '{hub_user}'",
                        confirm=True,
                        allow_auto=True,
                    )
                    break

                accounts: list[tuple[str, str]] = [(gw_user, gw_pass)]
                if hub_user != gw_user:
                    accounts.append((hub_user, hub_pass))

                while prompt_yes_no("Thêm tài khoản MQTT phụ khác (ví dụ để debug bằng MQTTX)?", default=False):
                    extra_user = prompt_text("Username phụ", validator=_validate_mqtt_username)
                    if any(u == extra_user for u, _ in accounts):
                        warn(f"Username '{extra_user}' đã tồn tại trong danh sách.")
                        continue
                    extra_pass = prompt_password(f"Mật khẩu cho '{extra_user}'", confirm=True, allow_auto=True)
                    accounts.append((extra_user, extra_pass))

                create_mosquitto_passwd_file(passwd_bin, passwd_file, accounts)
                ok(f"Đã tạo file mật khẩu Mosquitto: {passwd_file} ({len(accounts)} tài khoản)")
                allow_anonymous = False
        else:
            gw_user = ""
            gw_pass = ""
            hub_user = ""
            hub_pass = ""
            allow_anonymous = True
            warn("Broker cục bộ sẽ chạy không yêu cầu mật khẩu (allow_anonymous true).")

        local_conf_rel = "data/mosquitto.local.conf"
        write_mosquitto_local_conf(
            gateway_dir / local_conf_rel,
            port=port,
            allow_anonymous=allow_anonymous,
            passwd_rel_path="deploy/passwd",
        )
        ok(f"Đã sinh cấu hình Mosquitto cục bộ: {gateway_dir / local_conf_rel}")

        return {
            "broker_mode": "local",
            "mqtt_local": {
                "host": "127.0.0.1",
                "port": port,
                "username": gw_user,
                "password": gw_pass,
            },
            "mosquitto_bin": str(mosq_bin),
            "mosquitto_conf": local_conf_rel,
            "allow_anonymous": allow_anonymous,
            "hub_username": hub_user,
            "hub_password": hub_pass,
        }

    # --- Chế độ External Broker ---
    info("Cấu hình kết nối tới MQTT Broker ngoài:")
    ext_host = prompt_text(
        "Host / IP của MQTT Broker ngoài",
        default=str(existing_mqtt.get("host") or "127.0.0.1"),
    )
    ext_port = prompt_int(
        "Port của MQTT Broker ngoài",
        default=int(existing_mqtt.get("port") or 1883),
    )

    if is_tcp_port_open(ext_host, ext_port, timeout=2.5):
        ok(f"Kiểm tra TCP tới {ext_host}:{ext_port} thành công!")
    else:
        warn(
            f"Chưa kết nối được TCP tới {ext_host}:{ext_port}. "
            "Vẫn có thể lưu cấu hình nếu broker sẽ bật sau."
        )

    use_auth = prompt_yes_no("MQTT Broker ngoài có yêu cầu username/password không?", default=True)
    if use_auth:
        ext_user = prompt_text(
            "MQTT Username",
            default=str(existing_mqtt.get("username") or "gateway"),
            validator=_validate_mqtt_username,
        )
        old_ext_pass = str(existing_mqtt.get("password") or "")
        has_old_pass = _is_real_secret(old_ext_pass)
        ext_pass = prompt_password(
            "MQTT Password" + (" (Enter để giữ mật khẩu cũ)" if has_old_pass else ""),
            confirm=False,
            allow_empty=True,
        )
        if not ext_pass and has_old_pass:
            ext_pass = old_ext_pass
    else:
        ext_user = ""
        ext_pass = ""

    return {
        "broker_mode": "external",
        "mqtt_local": {
            "host": ext_host,
            "port": ext_port,
            "username": ext_user,
            "password": ext_pass,
        },
        "mosquitto_bin": None,
        "mosquitto_conf": None,
        "allow_anonymous": not use_auth,
        "hub_username": ext_user,
        "hub_password": ext_pass,
    }


# =============================================================================
# Cấu hình Gateway (Web Local, Nodes, Cloud)
# =============================================================================

def configure_gateway_options(cfg: dict[str, Any]) -> None:
    # --- Web Local ---
    api_cfg = cfg.setdefault("api", {})
    web_enabled = prompt_yes_no(
        "Bật giao diện Web Local (FastAPI + WebSocket)?",
        default=bool(api_cfg.get("enabled", True)),
    )
    api_cfg["enabled"] = web_enabled
    api_cfg["host"] = str(api_cfg.get("host", "0.0.0.0"))
    if web_enabled:
        api_cfg["port"] = prompt_int("Cổng Web Local", default=int(api_cfg.get("port", 8000)))

    # --- Nodes ---
    cur_nodes = [str(n.get("node_id", "")).strip() for n in cfg.get("nodes", []) if n.get("node_id")]
    default_nodes_str = ",".join(cur_nodes) if cur_nodes else "node1"
    nodes_raw = prompt_text(
        "Danh sách node_id (cách nhau bởi dấu phẩy)",
        default=default_nodes_str,
    )
    node_ids = [n.strip() for n in nodes_raw.split(",") if n.strip()]
    if not node_ids:
        node_ids = ["node1"]

    old_timeouts = {
        str(n.get("node_id")): n.get("offline_after_s", 8)
        for n in cfg.get("nodes", [])
        if isinstance(n, dict)
    }
    cfg["nodes"] = [
        {"node_id": nid, "offline_after_s": old_timeouts.get(nid, 8)}
        for nid in dict.fromkeys(node_ids)
    ]

    # --- Ngưỡng điều khiển mặc định ---
    defaults = cfg.setdefault("defaults", {})
    if prompt_yes_no("Tùy chỉnh ngưỡng điều khiển quạt mặc định (t_on/t_max/hyst)?", default=False):
        t_on = prompt_float("Nhiệt độ bật quạt ctrl_t_on (°C)", float(defaults.get("ctrl_t_on", 28.0)), min_val=-40, max_val=60)
        while True:
            t_max = prompt_float("Nhiệt độ quạt 100% ctrl_t_max (°C)", float(defaults.get("ctrl_t_max", 34.0)), min_val=-40, max_val=60)
            if t_max > t_on:
                break
            warn("ctrl_t_max phải lớn hơn ctrl_t_on.")
        hyst = prompt_float("Độ trễ tắt quạt ctrl_hyst (°C)", float(defaults.get("ctrl_hyst", 1.0)), min_val=0.1, max_val=20.0)
        defaults["ctrl_t_on"] = t_on
        defaults["ctrl_t_max"] = t_max
        defaults["ctrl_hyst"] = hyst

    # --- Cloud targets (CoreIOT / ThingsBoard local) ---
    clouds = cfg.setdefault("clouds", [])
    cloud_map = {str(c.get("name")): c for c in clouds if isinstance(c, dict) and c.get("name")}

    if prompt_yes_no("Cấu hình đồng bộ Cloud (CoreIOT / ThingsBoard local) ngay bây giờ?", default=False):
        for cname, label, default_host, default_port, default_sync in [
            ("coreiot", "CoreIOT (T15)", "app.coreiot.io", 1883, True),
            ("tb_local", "ThingsBoard tự host (N07)", "127.0.0.1", 1884, False),
        ]:
            c_cfg = cloud_map.get(cname)
            if c_cfg is None:
                c_cfg = {
                    "name": cname,
                    "enabled": False,
                    "host": default_host,
                    "port": default_port,
                    "token": "CHANGE_ME",
                    "tls": False,
                    "sync_config": default_sync,
                }
                clouds.append(c_cfg)
                cloud_map[cname] = c_cfg

            enable_c = prompt_yes_no(f"Bật đồng bộ {label}?", default=bool(c_cfg.get("enabled", False)))
            c_cfg["enabled"] = enable_c
            if enable_c:
                c_cfg["host"] = prompt_text(f"  [{cname}] Host", default=str(c_cfg.get("host") or default_host))
                c_cfg["port"] = prompt_int(f"  [{cname}] Port", default=int(c_cfg.get("port") or default_port))
                c_cfg["tls"] = prompt_yes_no(f"  [{cname}] Bật TLS?", default=bool(c_cfg.get("tls", False)))
                existing_tok = str(c_cfg.get("token") or "")
                has_tok = existing_tok != "" and existing_tok.upper() != "CHANGE_ME"
                tok = prompt_password(
                    f"  [{cname}] Access Token" + (" (Enter để giữ token cũ)" if has_tok else ""),
                    confirm=False,
                    allow_empty=has_tok,
                )
                if tok:
                    c_cfg["token"] = tok
    else:
        info("Giữ nguyên cấu hình Cloud hiện tại (có thể bật và dán token sau trên Web Local).")


# =============================================================================
# Quản lý trạng thái triển khai & khởi chạy tiến trình
# =============================================================================

def save_deploy_state(gateway_dir: Path, state: dict[str, Any]) -> Path:
    state_path = gateway_dir / "data" / "deploy_state.json"
    state_path.parent.mkdir(parents=True, exist_ok=True)
    # Tuyệt đối không ghi mật khẩu vào file trạng thái
    safe_state = {
        "broker_mode": state["broker_mode"],
        "mosquitto_bin": state.get("mosquitto_bin"),
        "mosquitto_conf": state.get("mosquitto_conf"),
        "broker_host": state["broker_host"],
        "broker_port": state["broker_port"],
        "allow_anonymous": state.get("allow_anonymous", False),
        "hub_username": state.get("hub_username", ""),
        "web_enabled": state.get("web_enabled", True),
        "web_port": state.get("web_port", 8000),
    }
    state_path.write_text(json.dumps(safe_state, indent=2, ensure_ascii=False), encoding="utf-8")
    return state_path


def load_deploy_state(gateway_dir: Path) -> dict[str, Any]:
    state_path = gateway_dir / "data" / "deploy_state.json"
    if not state_path.is_file():
        raise FileNotFoundError(
            f"Chưa có file {state_path}. Hãy chạy 'python deploy_local.py' (không có --start-only) trước."
        )
    return json.loads(state_path.read_text(encoding="utf-8"))


def _stream_output(proc: subprocess.Popen[str], prefix: str) -> None:
    assert proc.stdout is not None
    try:
        for line in proc.stdout:
            print(f"[{prefix}] {line}", end="", flush=True)
    except ValueError:
        pass


def _terminate_proc(proc: subprocess.Popen[Any], name: str, timeout: float = 5.0) -> None:
    if proc.poll() is not None:
        return
    info(f"Đang dừng {name} (PID {proc.pid}) ...")
    try:
        proc.terminate()
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        warn(f"{name} không phản hồi, buộc dừng...")
        proc.kill()
        proc.wait(timeout=3.0)
    except OSError:
        pass


def launch_stack(
    gateway_dir: Path,
    vpy: Path,
    state: dict[str, Any],
    *,
    run_fake_node: bool = False,
    fake_node_user: str = "",
    fake_node_pass: str = "",
) -> int:
    procs: list[tuple[str, subprocess.Popen[str]]] = []

    def _spawn(name: str, cmd: list[str]) -> subprocess.Popen[str]:
        p = subprocess.Popen(
            cmd,
            cwd=str(gateway_dir),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
        )
        t = threading.Thread(target=_stream_output, args=(p, name), daemon=True)
        t.start()
        procs.append((name, p))
        return p

    stop_requested = False

    def _on_signal(signum: int, frame: Any) -> None:
        nonlocal stop_requested
        stop_requested = True

    signal.signal(signal.SIGINT, _on_signal)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _on_signal)

    banner("KHỞI CHẠY LOCAL GATEWAY (nhấn Ctrl+C để dừng toàn bộ)")
    try:
        # 1. Khởi chạy Mosquitto cục bộ nếu chọn chế độ local
        if state["broker_mode"] == "local":
            mosq_bin = state.get("mosquitto_bin")
            mosq_conf = state.get("mosquitto_conf")
            broker_port = int(state["broker_port"])
            if not mosq_bin or not Path(mosq_bin).is_file():
                found_m, _ = find_mosquitto_binaries()
                if not found_m:
                    err("Không tìm thấy file chạy mosquitto. Hãy chạy lại setup.")
                    return 1
                mosq_bin = str(found_m)
            if not mosq_conf or not (gateway_dir / mosq_conf).is_file():
                err(f"Không tìm thấy cấu hình Mosquitto: {gateway_dir / str(mosq_conf)}")
                return 1
            if is_tcp_port_open("127.0.0.1", broker_port):
                print_stop_mosquitto_service_help(broker_port)
                err(f"Không thể khởi chạy Mosquitto cục bộ vì cổng {broker_port} đang bận.")
                return 1

            info(f"Khởi chạy Mosquitto trên cổng {broker_port} ...")
            mosq_proc = _spawn("MOSQUITTO", [mosq_bin, "-c", str(mosq_conf), "-v"])

            # Đợi Mosquitto mở cổng
            ready = False
            for _ in range(30):
                if mosq_proc.poll() is not None:
                    err(f"Mosquitto đã dừng đột ngột (mã thoát {mosq_proc.returncode}).")
                    return 1
                if is_tcp_port_open("127.0.0.1", broker_port, timeout=0.2):
                    ready = True
                    break
                time.sleep(0.15)
            if not ready:
                warn(f"Mosquitto chưa mở cổng {broker_port} sau 4.5s, vẫn tiếp tục khởi chạy Gateway...")
            else:
                ok(f"Mosquitto đã sẵn sàng tại cổng {broker_port}.")

        # 2. Khởi chạy Gateway Python
        info("Khởi chạy IoT Gateway (python -m app.main) ...")
        gw_cmd = [str(vpy), "-m", "app.main"]
        if not state.get("web_enabled", True):
            gw_cmd.append("--no-web")
        gw_proc = _spawn("GATEWAY", gw_cmd)

        # 3. Tùy chọn chạy kèm fake_node.py để test nhanh
        if run_fake_node:
            fake_script = gateway_dir / "tools" / "fake_node.py"
            if fake_script.is_file():
                time.sleep(1.0)
                fake_cmd = [
                    str(vpy),
                    str(fake_script),
                    "--host",
                    str(state["broker_host"]),
                    "--port",
                    str(state["broker_port"]),
                ]
                if fake_node_user:
                    fake_cmd.extend(["--username", fake_node_user, "--password", fake_node_pass])
                info("Khởi chạy giả lập cảm biến (tools/fake_node.py) ...")
                _spawn("FAKE_NODE", fake_cmd)
            else:
                warn(f"Không tìm thấy {fake_script}, bỏ qua chế độ giả lập.")

        if state.get("web_enabled", True):
            web_port = int(state.get("web_port", 8000))
            lan_ip = detect_lan_ip()
            ok(f"Mở Web Local tại: http://127.0.0.1:{web_port}  (LAN: http://{lan_ip}:{web_port})")

        # Vòng theo dõi tiến trình con
        while not stop_requested:
            if gw_proc.poll() is not None:
                warn(f"Gateway đã kết thúc (mã thoát {gw_proc.returncode}).")
                return gw_proc.returncode or 0
            for name, p in procs:
                if name == "MOSQUITTO" and p.poll() is not None:
                    err(f"Mosquitto cục bộ đã dừng đột ngột (mã thoát {p.returncode}).")
                    return 1
            time.sleep(0.3)

    except KeyboardInterrupt:
        pass
    finally:
        print()
        # Dừng theo thứ tự ngược: fake_node -> gateway -> mosquitto
        for name, p in reversed(procs):
            _terminate_proc(p, name)
        ok("Đã dừng toàn bộ dịch vụ.")

    return 0


def print_summary(
    gateway_dir: Path,
    state: dict[str, Any],
    lan_ip: str,
) -> None:
    banner("TÓM TẮT TRIỂN KHAI LOCAL GATEWAY")
    print(f"  Thư mục gateway : {gateway_dir}")
    print(f"  File cấu hình   : {gateway_dir / 'config.yaml'}")
    print(f"  Chế độ Broker   : {'Mosquitto cục bộ trên máy này' if state['broker_mode'] == 'local' else 'MQTT Broker ngoài'}")
    if state["broker_mode"] == "local":
        print(f"  Mosquitto conf  : {gateway_dir / str(state['mosquitto_conf'])}")
        print(f"  Cổng MQTT       : {state['broker_port']} (lắng nghe 0.0.0.0)")
        print(f"  Xác thực MQTT   : {'Không (anonymous)' if state['allow_anonymous'] else 'Có (deploy/passwd)'}")
    else:
        print(f"  Broker ngoài    : {state['broker_host']}:{state['broker_port']}")

    if state.get("web_enabled", True):
        wport = state.get("web_port", 8000)
        print(f"  Web Local       : http://127.0.0.1:{wport}")
        print(f"  Web từ LAN/ĐT   : http://{lan_ip}:{wport}")

    print()
    info("Thông số để nhập trên trang cấu hình ESP#2 Hub (http://192.168.4.1/settings):")
    esp_broker_host = lan_ip if state["broker_mode"] == "local" else state["broker_host"]
    print(f"    - Broker Host / IP : {esp_broker_host}")
    print(f"    - Port             : {state['broker_port']}")
    if state.get("allow_anonymous"):
        print("    - Username / Pass  : (để trống)")
    else:
        hub_u = state.get("hub_username") or "hub"
        print(f"    - Username         : {hub_u}")
        print("    - Password         : <mật khẩu bạn vừa đặt cho tài khoản Hub>")

    print()
    print_firewall_help(
        state["broker_mode"],
        int(state["broker_port"]),
        bool(state.get("web_enabled", True)),
        int(state.get("web_port", 8000)),
    )
    print()
    info("Lần sau muốn bật nhanh lại không cần hỏi lại cấu hình, chạy:")
    print("    python deploy_local.py --start-only")


# =============================================================================
# Main
# =============================================================================

def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Wizard triển khai IoT Local Gateway (Python + Mosquitto + Web Local)."
    )
    p.add_argument(
        "--start-only",
        action="store_true",
        help="Bỏ qua bước cấu hình, khởi chạy ngay theo cấu hình đã triển khai trước đó.",
    )
    p.add_argument(
        "--setup-only",
        action="store_true",
        help="Chỉ cài đặt môi trường và sinh file cấu hình, không tự khởi chạy.",
    )
    p.add_argument(
        "--skip-install",
        action="store_true",
        help="Bỏ qua bước cài đặt pip requirements (dùng khi .venv đã sẵn sàng).",
    )
    p.add_argument(
        "--gateway-dir",
        default=None,
        help="Đường dẫn thư mục gateway/ (mặc định: thư mục chứa script này).",
    )
    return p.parse_args()


def main() -> int:
    _configure_stdio()
    args = parse_args()

    if sys.version_info < MIN_PYTHON:
        err(
            f"Cần Python {MIN_PYTHON[0]}.{MIN_PYTHON[1]}+, "
            f"hiện tại là {sys.version_info.major}.{sys.version_info.minor}."
        )
        return 1

    gateway_dir = (
        Path(args.gateway_dir).resolve()
        if args.gateway_dir
        else Path(__file__).resolve().parent
    )
    if not (gateway_dir / "app" / "main.py").is_file():
        err(f"Thư mục không hợp lệ (không tìm thấy app/main.py): {gateway_dir}")
        return 1

    if args.start_only and args.setup_only:
        err("Không thể dùng đồng thời --start-only và --setup-only.")
        return 1

    if args.start_only:
        try:
            state = load_deploy_state(gateway_dir)
            vpy = ensure_venv_and_deps(gateway_dir, skip_install=True)
        except Exception as exc:
            err(str(exc))
            return 1
        return launch_stack(gateway_dir, vpy, state)

    banner("TRỢ LÝ TRIỂN KHAI IOT LOCAL GATEWAY")
    lan_ip = detect_lan_ip()
    info(f"Hệ điều hành : {platform.system()} {platform.release()}")
    info(f"Python       : {sys.version.split()[0]}")
    info(f"IP LAN máy   : {lan_ip}")
    info(f"Thư mục      : {gateway_dir}")

    config_path = gateway_dir / "config.yaml"
    state_path = gateway_dir / "data" / "deploy_state.json"
    prev_state: dict[str, Any] | None = None
    if state_path.is_file() and config_path.is_file():
        try:
            prev_state = load_deploy_state(gateway_dir)
        except Exception:
            prev_state = None

    # Nếu đã từng triển khai trước đó và không ép --setup-only -> hỏi chạy luôn hay cấu hình lại
    if prev_state is not None and not args.setup_only:
        print()
        mode_desc = (
            f"Mosquitto cục bộ (cổng {prev_state.get('broker_port')})"
            if prev_state.get("broker_mode") == "local"
            else f"Broker ngoài ({prev_state.get('broker_host')}:{prev_state.get('broker_port')})"
        )
        web_desc = (
            f"Bật (cổng {prev_state.get('web_port', 8000)})"
            if prev_state.get("web_enabled", True)
            else "Tắt"
        )
        info(f"Phát hiện cấu hình triển khai trước đó: Broker = {mode_desc} | Web Local = {web_desc}")
        rerun_choice = prompt_choice(
            "Bạn muốn làm gì?",
            [
                ("start", "Khởi chạy ngay theo cấu hình đã triển khai"),
                ("reconfigure", "Cấu hình lại / chỉnh sửa cấu hình triển khai"),
            ],
            default=1,
        )
        if rerun_choice == "start":
            try:
                vpy = ensure_venv_and_deps(
                    gateway_dir,
                    skip_install=args.skip_install or venv_python_path(gateway_dir).is_file(),
                )
            except Exception as exc:
                err(f"Lỗi môi trường Python: {exc}")
                return 1
            return launch_stack(gateway_dir, vpy, prev_state)

    total_steps = 4

    # Bước 1: Môi trường Python
    step_header(1, total_steps, "Chuẩn bị môi trường Python (.venv & thư viện)")
    try:
        vpy = ensure_venv_and_deps(gateway_dir, skip_install=args.skip_install)
    except Exception as exc:
        err(f"Lỗi chuẩn bị môi trường Python: {exc}")
        return 1

    # Đọc config gốc (giữ lại config.yaml hiện có làm mặc định nếu người dùng muốn)
    example_path = gateway_dir / "config.example.yaml"
    if not example_path.is_file():
        err(f"Không tìm thấy {example_path}")
        return 1

    base_source = example_path
    if config_path.is_file():
        warn(f"Đã phát hiện file cấu hình hiện có: {config_path}")
        if prompt_yes_no("Kế thừa các giá trị đang có trong config.yaml làm mặc định?", default=True):
            base_source = config_path

    cfg = load_yaml_via_venv(vpy, base_source)

    # Bước 2: Chọn & cấu hình MQTT Broker
    step_header(2, total_steps, "Cấu hình MQTT Broker (Cục bộ hoặc Broker ngoài)")
    try:
        broker_result = configure_mqtt_broker(
            gateway_dir,
            cfg.get("mqtt_local", {}),
            prev_state=prev_state,
        )
    except Exception as exc:
        err(f"Lỗi cấu hình MQTT Broker: {exc}")
        return 1
    cfg["mqtt_local"] = broker_result["mqtt_local"]

    # Bước 3: Cấu hình Web Local, Nodes & Cloud
    step_header(3, total_steps, "Cấu hình Gateway (Web Local, Nodes, Cloud)")
    configure_gateway_options(cfg)

    # Lưu config.yaml (backup bản cũ vào data/ vốn đã được gitignore)
    if config_path.is_file():
        backup_path = gateway_dir / "data" / "config.yaml.bak"
        backup_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(config_path, backup_path)
        info(f"Đã sao lưu cấu hình cũ sang data/{backup_path.name}")

    save_yaml_via_venv(vpy, config_path, cfg)
    ok(f"Đã lưu cấu hình gateway vào {config_path}")

    state = {
        "broker_mode": broker_result["broker_mode"],
        "mosquitto_bin": broker_result["mosquitto_bin"],
        "mosquitto_conf": broker_result["mosquitto_conf"],
        "broker_host": cfg["mqtt_local"]["host"],
        "broker_port": cfg["mqtt_local"]["port"],
        "allow_anonymous": broker_result["allow_anonymous"],
        "hub_username": broker_result["hub_username"],
        "web_enabled": bool(cfg.get("api", {}).get("enabled", True)),
        "web_port": int(cfg.get("api", {}).get("port", 8000)),
    }
    save_deploy_state(gateway_dir, state)

    # Bước 4: Tóm tắt & khởi chạy
    step_header(4, total_steps, "Hoàn tất & Khởi chạy")
    print_summary(gateway_dir, state, lan_ip)

    if args.setup_only:
        ok("Hoàn tất cài đặt (--setup-only).")
        return 0

    if not prompt_yes_no("Khởi chạy Local Gateway ngay bây giờ?", default=True):
        ok("Đã lưu cấu hình. Khi nào cần chạy, gõ: python deploy_local.py --start-only")
        return 0

    run_fake = False
    fake_user = broker_result["hub_username"]
    fake_pass = broker_result["hub_password"]
    if (gateway_dir / "tools" / "fake_node.py").is_file():
        run_fake = prompt_yes_no(
            "Chạy kèm giả lập cảm biến (tools/fake_node.py) để test ngay không cần ESP thật?",
            default=False,
        )
        if run_fake and not state["allow_anonymous"] and not fake_pass:
            fake_pass = prompt_password(
                f"Nhập mật khẩu tài khoản '{fake_user}' để chạy fake_node.py",
                confirm=False,
            )

    return launch_stack(
        gateway_dir,
        vpy,
        state,
        run_fake_node=run_fake,
        fake_node_user=fake_user,
        fake_node_pass=fake_pass,
    )


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\nĐã hủy bởi người dùng.")
        sys.exit(130)
