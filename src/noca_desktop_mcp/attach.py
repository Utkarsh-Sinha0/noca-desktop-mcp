"""Universal Harness Auto-Attacher: idempotently attaches/detaches noca-desktop-mcp
to OpenCode, Claude Desktop/Code, Cursor, Windsurf, Zed, or any custom JSON MCP config."""

from __future__ import annotations

import json
import os
import platform
import shutil
import threading
import time
from pathlib import Path
from typing import Any


def _xdg_config_home(home: Path) -> Path:
    xdg = os.environ.get("XDG_CONFIG_HOME", "").strip()
    return Path(xdg) if xdg else (home / ".config")


def default_harness_path(harness: str) -> Path:
    home = Path.home()
    sys_name = platform.system()
    h = harness.lower()
    if h == "opencode":
        return Path.cwd() / "opencode.json"
    if h in {"claude", "claude-desktop"}:
        if sys_name == "Windows":
            return (
                Path(os.environ.get("APPDATA", home))
                / "Claude"
                / "claude_desktop_config.json"
            )
        if sys_name == "Darwin":
            return (
                home
                / "Library"
                / "Application Support"
                / "Claude"
                / "claude_desktop_config.json"
            )
        return _xdg_config_home(home) / "Claude" / "claude_desktop_config.json"
    if h == "claude-code":
        return home / ".claude.json"
    if h == "cursor":
        return home / ".cursor" / "mcp.json"
    if h == "windsurf":
        return home / ".codeium" / "windsurf" / "mcp_config.json"
    if h == "zed":
        if sys_name == "Windows":
            return Path(os.environ.get("APPDATA", home)) / "Zed" / "settings.json"
        return _xdg_config_home(home) / "zed" / "settings.json"
    if h == "cline":
        return home / ".cline" / "mcp_settings.json"
    if h == "roo":
        return home / ".roo" / "mcp_settings.json"
    raise ValueError(
        f"Unsupported harness '{harness}'. Pass --path for a custom JSON config."
    )


def detect_installed_harnesses() -> list[str]:
    """Detect MCP harnesses already present on the user's machine."""
    home = Path.home()
    found: list[str] = []
    for name in ("opencode", "claude", "claude-code", "cursor", "windsurf", "zed", "cline", "roo"):
        try:
            p = default_harness_path(name)
        except Exception:
            continue
        # Only check parent dir existence when the parent is a dedicated app folder (never $HOME or cwd).
        parent_is_dedicated = name not in {"opencode", "claude-code"} and p.parent != home
        if p.exists() or (parent_is_dedicated and p.parent.exists()):
            found.append(name)
    return found


def _entry_for_harness(
    harness: str, profile: str, server_name: str
) -> tuple[str, dict[str, Any]]:
    h = harness.lower()
    args = ["serve", "--profile", profile]
    if h == "opencode":
        # OpenCode expands {env:NAME} (and {file:path}); shell-style ${NAME} is passed through literally.
        return "mcp", {
            "type": "local",
            "command": ["noca-desktop-mcp", *args],
            "environment": {"NOCA_SERVICE_TOKEN": "{env:NOCA_SERVICE_TOKEN}"},
            "enabled": True,
        }
    if h == "zed":
        return "context_servers", {
            "command": {
                "path": "noca-desktop-mcp",
                "args": args,
                "env": {"NOCA_SERVICE_TOKEN": "${NOCA_SERVICE_TOKEN}"},
            }
        }
    # Standard mcpServers shape (Claude Desktop, Claude Code, Cursor, Windsurf, Cline, Roo, custom)
    return "mcpServers", {
        "command": "noca-desktop-mcp",
        "args": args,
        "env": {"NOCA_SERVICE_TOKEN": "${NOCA_SERVICE_TOKEN}"},
    }


def _read_json_object(target: Path) -> dict[str, Any]:
    raw = target.read_text(encoding="utf-8-sig")
    if not raw.strip():
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(
            f"Invalid JSON in {target} (line {exc.lineno}, col {exc.colno}): {exc.msg}"
        ) from exc
    if not isinstance(parsed, dict):
        raise ValueError(f"Expected top-level JSON object in {target}")
    return parsed


def _atomic_write_json(target: Path, data: dict[str, Any]) -> None:
    tmp = target.with_name(f".{target.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, target)


def attach_to_harness(
    *,
    harness: str,
    profile: str = "deepseek-vision",
    config_path: str | Path | None = None,
    server_name: str = "noca-desktop",
    dry_run: bool = False,
) -> dict[str, Any]:
    target = Path(config_path) if config_path else default_harness_path(harness)
    root_key, entry = _entry_for_harness(harness, profile, server_name)

    data: dict[str, Any] = _read_json_object(target) if target.exists() else {}

    section = data.setdefault(root_key, {})
    if not isinstance(section, dict):
        raise ValueError(f"Expected JSON object at '{root_key}' in {target}")
    section[server_name] = entry

    backup_path = None
    if not dry_run:
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            backup_path = target.with_name(f"{target.name}.{time.time_ns()}.bak")
            shutil.copyfile(target, backup_path)
        _atomic_write_json(target, data)

    return {
        "ok": True,
        "harness": harness,
        "target_path": str(target),
        "backup_path": str(backup_path) if backup_path else None,
        "dry_run": dry_run,
        "attached_key": f"{root_key}.{server_name}",
    }


def detach_from_harness(
    *,
    harness: str,
    config_path: str | Path | None = None,
    server_name: str = "noca-desktop",
) -> dict[str, Any]:
    target = Path(config_path) if config_path else default_harness_path(harness)
    if not target.exists():
        return {"ok": True, "removed": False, "target_path": str(target)}
    root_key, _ = _entry_for_harness(harness, "deepseek-vision", server_name)
    data = _read_json_object(target)
    removed = False
    if isinstance(data.get(root_key), dict) and server_name in data[root_key]:
        data[root_key].pop(server_name)
        _atomic_write_json(target, data)
        removed = True
    return {"ok": True, "removed": removed, "target_path": str(target)}
