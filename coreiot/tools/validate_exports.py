"""Validate CoreIOT JSON exports and scan the coreiot/ directory for leaked secrets.

Usage:
    python coreiot/tools/validate_exports.py
    python coreiot/tools/validate_exports.py --strict
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Sequence

# Resolve paths relative to this script (coreiot/tools/validate_exports.py)
COREIOT_DIR = Path(__file__).resolve().parent.parent

EXPORT_SPECS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    (
        "dashboard.json",
        "Dashboard (T11)",
        ("title", "configuration"),
    ),
    (
        "rulechain.json",
        "RuleChain (T12)",
        ("ruleChain", "metadata"),
    ),
    (
        "device_profile.json",
        "Device Profile & Alarm Rules (T13)",
        ("name", "profileData"),
    ),
)

SKIP_DIRS: frozenset[str] = frozenset(
    {
        "__pycache__",
        ".pytest_cache",
        ".git",
        ".mypy_cache",
        ".venv",
        "venv",
        "node_modules",
    }
)

SKIP_SUFFIXES: frozenset[str] = frozenset(
    {
        ".pyc",
        ".pyo",
        ".pyd",
        ".png",
        ".jpg",
        ".jpeg",
        ".gif",
        ".ico",
        ".pdf",
        ".zip",
        ".gz",
        ".exe",
        ".dll",
        ".so",
    }
)

# Values that clearly indicate placeholders or empty defaults, not real secrets.
PLACEHOLDER_RE = re.compile(
    r"^(?:"
    r"your[_-]?.*|replace[_-]?.*|changeme|example[_-]?.*|placeholder|"
    r"dummy[_-]?.*|fake[_-]?.*|test[_-]?token|sample[_-]?.*|"
    r"<[^>]+>|\$\{[^}]+\}|x{3,}|\*{3,}|\.{3,}|none|null|empty|todo|"
    r"coreiot_token|access_token|token_here|paste_.*|dan_.*"
    r")$",
    re.IGNORECASE,
)

# Secret detection patterns: (rule_name, compiled_regex)
# Each pattern captures the candidate secret value in group("val") when applicable.
SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "COREIOT_TOKEN assignment",
        re.compile(
            r"""\bCOREIOT_TOKEN\s*[:=]\s*["']?(?P<val>[A-Za-z0-9._\-/+=]{8,})["']?"""
        ),
    ),
    (
        "Hardcoded access token / credentialsId",
        re.compile(
            r"""["']?(?:access[_-]?token|credentialsId|auth[_-]?token|api[_-]?key)["']?\s*[:=]\s*["'](?P<val>[A-Za-z0-9._\-/+=]{12,})["']""",
            re.IGNORECASE,
        ),
    ),
    (
        "Hardcoded password",
        re.compile(
            r"""["']?(?:password|passwd|db_pass|mqtt_password)["']?\s*[:=]\s*["'](?P<val>[^"'\s]{6,})["']""",
            re.IGNORECASE,
        ),
    ),
    (
        "Bearer token",
        re.compile(
            r"""\bBearer\s+(?P<val>[A-Za-z0-9._\-/+=]{16,})\b"""
        ),
    ),
    (
        "JWT token",
        re.compile(
            r"""(?P<val>\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b)"""
        ),
    ),
    (
        "Private key block",
        re.compile(
            r"""(?P<val>-----BEGIN\s+(?:RSA\s+|EC\s+|OPENSSH\s+)?PRIVATE\s+KEY-----)"""
        ),
    ),
)


@dataclass(frozen=True)
class ExportCheckResult:
    """Result of validating a single CoreIOT JSON export file."""

    filename: str
    label: str
    status: str  # "OK", "MISSING", "INVALID"
    detail: str


@dataclass(frozen=True)
class SecretFinding:
    """Represents a potential leaked secret found during regex scanning."""

    path: Path
    line_no: int
    rule_name: str
    masked_value: str


def mask_secret(value: str) -> str:
    """Mask a secret string so validation output never prints raw credentials."""
    if len(value) <= 6:
        return "*" * len(value)
    return f"{value[:3]}{'*' * min(len(value) - 5, 12)}{value[-2:]}"


def is_placeholder(value: str) -> bool:
    """Return True if a matched value is clearly a placeholder or template token."""
    cleaned = value.strip()
    if not cleaned:
        return True
    if PLACEHOLDER_RE.match(cleaned):
        return True
    # Ignore obvious template markers like <TOKEN> or ${TOKEN}
    if any(marker in cleaned for marker in ("<", ">", "${", "{{", "}}")):
        return True
    return False


def is_local_env_file(path: Path) -> bool:
    """Return True for local gitignored .env files (excluding .env.example)."""
    name = path.name.lower()
    if name == ".env.example":
        return False
    return name == ".env" or name.endswith(".env")


def validate_export_file(
    base_dir: Path,
    filename: str,
    label: str,
    expected_keys: Sequence[str],
) -> ExportCheckResult:
    """Validate existence, JSON syntax, and basic structure of one export file."""
    file_path = base_dir / filename
    if not file_path.exists():
        return ExportCheckResult(
            filename=filename,
            label=label,
            status="MISSING",
            detail="Not yet exported from CoreIOT",
        )

    try:
        raw_text = file_path.read_text(encoding="utf-8")
    except OSError as exc:
        return ExportCheckResult(
            filename=filename,
            label=label,
            status="INVALID",
            detail=f"Cannot read file: {exc}",
        )

    if not raw_text.strip():
        return ExportCheckResult(
            filename=filename,
            label=label,
            status="INVALID",
            detail="File is empty",
        )

    try:
        data = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        return ExportCheckResult(
            filename=filename,
            label=label,
            status="INVALID",
            detail=f"Invalid JSON at line {exc.lineno}, col {exc.colno}: {exc.msg}",
        )

    if not isinstance(data, dict):
        return ExportCheckResult(
            filename=filename,
            label=label,
            status="INVALID",
            detail=f"Expected top-level JSON object, got {type(data).__name__}",
        )

    missing_keys = [key for key in expected_keys if key not in data]
    if missing_keys:
        return ExportCheckResult(
            filename=filename,
            label=label,
            status="OK",
            detail=(
                f"Valid JSON ({len(raw_text):,} bytes), "
                f"note: missing typical key(s) {', '.join(missing_keys)}"
            ),
        )

    return ExportCheckResult(
        filename=filename,
        label=label,
        status="OK",
        detail=f"Valid JSON ({len(raw_text):,} bytes)",
    )


def iter_scannable_files(root_dir: Path) -> tuple[list[Path], list[Path]]:
    """Collect text files under root_dir to scan and track skipped local .env files."""
    scannable: list[Path] = []
    skipped_env: list[Path] = []
    self_path = Path(__file__).resolve()

    for path in sorted(root_dir.rglob("*")):
        if not path.is_file():
            continue
        if any(part in SKIP_DIRS for part in path.relative_to(root_dir).parts):
            continue
        if path.suffix.lower() in SKIP_SUFFIXES:
            continue
        if is_local_env_file(path):
            skipped_env.append(path)
            continue
        if path.resolve() == self_path:
            continue
        scannable.append(path)

    return scannable, skipped_env


def scan_file_for_secrets(file_path: Path) -> list[SecretFinding]:
    """Scan a single UTF-8 text file line-by-line for potential leaked credentials."""
    try:
        content = file_path.read_text(encoding="utf-8")
    except (UnicodeDecodeError, OSError):
        return []

    findings: list[SecretFinding] = []
    for line_no, line in enumerate(content.splitlines(), start=1):
        for rule_name, pattern in SECRET_PATTERNS:
            for match in pattern.finditer(line):
                val = match.group("val")
                if is_placeholder(val):
                    continue
                findings.append(
                    SecretFinding(
                        path=file_path,
                        line_no=line_no,
                        rule_name=rule_name,
                        masked_value=mask_secret(val),
                    )
                )
    return findings


def check_gitignore_protects_env(root_dir: Path) -> bool:
    """Verify that coreiot/.gitignore explicitly ignores .env files."""
    gitignore_path = root_dir / ".gitignore"
    if not gitignore_path.exists():
        return False
    lines = [
        line.strip()
        for line in gitignore_path.read_text(encoding="utf-8").splitlines()
    ]
    return ".env" in lines


def scan_directory_for_secrets(
    root_dir: Path,
) -> tuple[list[SecretFinding], int, list[Path]]:
    """Scan all commitable files in root_dir for leaked tokens or passwords."""
    scannable, skipped_env = iter_scannable_files(root_dir)
    all_findings: list[SecretFinding] = []
    for file_path in scannable:
        all_findings.extend(scan_file_for_secrets(file_path))
    return all_findings, len(scannable), skipped_env


def validate_all(
    root_dir: Path = COREIOT_DIR,
    strict: bool = False,
) -> int:
    """Run export validation and secret scanning, print a report, and return exit code."""
    print(f"=== CoreIOT Export & Security Validation ({root_dir}) ===\n")

    # 1. Validate 3 CoreIOT JSON export files
    print("[1/2] Checking CoreIOT JSON exports:")
    export_results: list[ExportCheckResult] = [
        validate_export_file(root_dir, filename, label, keys)
        for filename, label, keys in EXPORT_SPECS
    ]

    missing_count = 0
    invalid_count = 0
    for res in export_results:
        if res.status == "OK":
            tag = "[OK]  "
        elif res.status == "MISSING":
            tag = "[WARN]"
            missing_count += 1
        else:
            tag = "[FAIL]"
            invalid_count += 1
        print(f"  {tag} coreiot/{res.filename:<20} ({res.label}): {res.detail}")

    if missing_count > 0:
        print(
            f"\n  Note: {missing_count}/{len(EXPORT_SPECS)} export file(s) not found yet. "
            "Export them from app.coreiot.io into coreiot/ before final submission."
        )

    # 2. Scan for leaked secrets / tokens
    print("\n[2/2] Scanning coreiot/ for leaked Access Tokens or passwords:")
    findings, scanned_count, skipped_env = scan_directory_for_secrets(root_dir)
    gitignore_ok = check_gitignore_protects_env(root_dir)

    print(f"  Scanned {scanned_count} commitable file(s).")
    if skipped_env:
        rel_env = ", ".join(str(p.relative_to(root_dir)) for p in skipped_env)
        if gitignore_ok:
            print(f"  [INFO] Skipped gitignored local env file(s): {rel_env}")
        else:
            print(
                f"  [FAIL] Local env file(s) present ({rel_env}) "
                "but coreiot/.gitignore does not ignore .env!"
            )

    if findings:
        for finding in findings:
            rel_path = finding.path.relative_to(root_dir)
            print(
                f"  [FAIL] coreiot/{rel_path}:{finding.line_no} "
                f"[{finding.rule_name}] -> {finding.masked_value}"
            )
    else:
        print("  [OK]   No leaked Access Tokens or passwords detected.")

    # Summary & exit code
    has_error = (
        invalid_count > 0
        or len(findings) > 0
        or (bool(skipped_env) and not gitignore_ok)
        or (strict and missing_count > 0)
    )

    print("\n=== Summary ===")
    if has_error:
        print("  Status: FAILED (see [FAIL] items above).")
        return 1
    if missing_count > 0:
        print(
            "  Status: PASSED WITH WARNINGS "
            f"({missing_count} export file(s) pending; run with --strict to enforce)."
        )
        return 0

    print("  Status: PASSED (all 3 JSON exports valid, 0 secret leaks).")
    return 0


def build_arg_parser() -> argparse.ArgumentParser:
    """Create CLI argument parser for validate_exports."""
    parser = argparse.ArgumentParser(
        prog="python coreiot/tools/validate_exports.py",
        description="Validate CoreIOT JSON exports and scan for leaked tokens/passwords.",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="Exit with code 1 if any of the 3 CoreIOT JSON export files are missing.",
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=COREIOT_DIR,
        help="Path to the coreiot/ directory (default: auto-detected).",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point."""
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    return validate_all(root_dir=args.root.resolve(), strict=args.strict)


if __name__ == "__main__":
    raise SystemExit(main())
