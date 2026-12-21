"""Cross-OS self-diagnostics (desktop_doctor) for Windows, macOS, and Linux."""

from __future__ import annotations

import os
import platform
import sys
from typing import Any

from .backend import DesktopBackend
from .config import AppConfig
from .ocr import probe_windows_ocr
from .perception import HAS_PIL


def run_doctor(cfg: AppConfig, backend: DesktopBackend) -> dict[str, Any]:
    os_name = platform.system()
    checks: list[dict[str, Any]] = []

    # 1. Python & optional Pillow
    checks.append(
        {
            "check": "python_version",
            "ok": sys.version_info >= (3, 11),
            "detail": platform.python_version(),
        }
    )
    checks.append(
        {
            "check": "pillow_vision_processing",
            "ok": HAS_PIL or not cfg.perception.vision_enabled,
            "detail": "installed"
            if HAS_PIL
            else "not installed (pip install 'noca-desktop-mcp[vision]' for SoM/blur)",
        }
    )

    # 2. OS-specific display server / permission hints + live capability probes
    if os_name == "Linux":
        wayland = bool(os.environ.get("WAYLAND_DISPLAY"))
        x11 = bool(os.environ.get("DISPLAY"))
        checks.append(
            {
                "check": "linux_display_server",
                "ok": x11,
                "detail": "X11 active"
                if x11
                else (
                    "Wayland detected (NOCA requires X11; fallback mode needed)"
                    if wayland
                    else "No DISPLAY set"
                ),
            }
        )
    elif os_name == "Windows":
        checks.append(
            {
                "check": "windows_interactive_session",
                "ok": True,
                "detail": "Run in logged-in unlocked user desktop (not Session 0 service). Per-monitor-v2 DPI supported by NOCA.",
            }
        )
        ocr_ok, ocr_detail = probe_windows_ocr()
        checks.append(
            {"check": "windows_ocr_winrt", "ok": ocr_ok, "detail": ocr_detail}
        )
        try:
            discovered = backend.list_windows()
        except Exception:
            discovered = []
        checks.append(
            {
                "check": "windows_ui_automation",
                "ok": len(discovered) > 0,
                "detail": (
                    f"{len(discovered)} window(s) discovered through NOCA accessibility provider"
                    if discovered
                    else "No windows discovered through NOCA accessibility provider"
                ),
            }
        )
    elif os_name == "Darwin":
        checks.append(
            {
                "check": "macos_tcc_permissions",
                "ok": True,
                "detail": "Ensure Screen Recording & Accessibility are granted to the stable NOCA controller executable path (note: macOS 27 TCC issue #83 may block Accessibility).",
            }
        )

    # 3. Token & NOCA controller health
    token_present = bool(os.environ.get(cfg.backends.noca_token_env))
    checks.append(
        {
            "check": "noca_bearer_token",
            "ok": token_present,
            "detail": f"env {cfg.backends.noca_token_env} {'set' if token_present else 'NOT set'}",
        }
    )

    health = backend.health()
    health_ok = bool(isinstance(health, dict) and health.get("ok", False))
    checks.append(
        {
            "check": "noca_controller_health",
            "ok": health_ok,
            "detail": health,
        }
    )

    # Optional sibling controllers (:8001 Browser CDP, :8002 Terminal) — informational, non-blocking
    from .controllers import NocaBrowserClient, NocaTerminalClient

    browser_h = NocaBrowserClient(lambda: cfg).health()
    terminal_h = NocaTerminalClient(lambda: cfg).health()

    return {
        "ok": all(c["ok"] for c in checks),
        "os": os_name,
        "arch": platform.machine(),
        "parallelism_mode": cfg.parallelism.mode,
        "stop_policy": cfg.parallelism.stop_policy,
        "security_preset": cfg.security.preset,
        "optional_controllers": {
            "browser_cdp_8001": bool(browser_h.get("ok")),
            "terminal_8002": bool(terminal_h.get("ok")),
        },
        "checks": checks,
    }
