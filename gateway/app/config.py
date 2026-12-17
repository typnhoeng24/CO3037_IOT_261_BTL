import logging
import os
from pathlib import Path
from typing import Any

import yaml

log = logging.getLogger("config")


def resolve_config_path(path: str | None = None) -> tuple[Path, Path]:
    """Trả về (file_đọc, file_ghi). Luôn ghi vào config.yaml để không ghi đè file mẫu."""
    requested = path or os.environ.get("GATEWAY_CONFIG") or "config.yaml"
    target = Path(requested)
    if target.exists():
        return target, target
    fallback = Path("config.example.yaml")
    if fallback.exists():
        log.warning("Khong tim thay %s, dung tam %s", target, fallback)
        return fallback, target
    raise FileNotFoundError(f"Khong tim thay file cau hinh: {target}")


def load_config(path: str | None = None) -> dict[str, Any]:
    read_path, _ = resolve_config_path(path)
    return yaml.safe_load(read_path.read_text(encoding="utf-8")) or {}


def save_config(cfg: dict[str, Any], path: str | Path = "config.yaml") -> Path:
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    text = yaml.safe_dump(cfg, sort_keys=False, allow_unicode=True)
    out.write_text(text, encoding="utf-8")
    return out
