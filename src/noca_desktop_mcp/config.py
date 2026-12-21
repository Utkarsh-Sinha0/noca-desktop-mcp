"""Hot-reloadable, fully customizable configuration engine for noca-desktop-mcp."""

from __future__ import annotations

import copy
import json
import os
import tomllib
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class ParallelismConfig:
    mode: str = "parallel_stealth"  # parallel_stealth | monitor_partition | virtual_session | yield_to_human | exclusive
    stop_policy: str = (
        "explicit_only"  # explicit_only | yield_on_collision | yield_on_any_input
    )
    human_monitors: list[int] = field(default_factory=lambda: [0])
    agent_monitors: list[int] = field(default_factory=lambda: [1])
    prefer_focusless_semantic: bool = True
    micro_idle_gap_ms: int = 150
    restore_cursor_and_focus: bool = True
    ghost_cursor_hud: bool = True
    pip_preview_window: bool = False


@dataclass
class PerceptionConfig:
    semantic_tree_enabled: bool = True
    delta_diff_enabled: bool = True
    tree_max_depth: int = 12
    tree_max_nodes: int = 400
    ocr_fallback_enabled: bool = True
    ocr_engine: str = "os_native"  # os_native | tesseract | off
    vision_enabled: bool = True
    som_overlay_enabled: bool = True
    som_box_font_px: int = 14
    screenshot_max_edge_px: int = 1280
    screenshot_format: str = "jpeg"
    screenshot_quality: int = 80


@dataclass
class ExecutionConfig:
    micro_macros_enabled: bool = True
    max_macro_steps: int = 10
    state_ttl_ms: int = 120000
    auto_refresh_on_ttl_expiry: bool = True
    wait_for_stable_ms: int = 250
    action_delay_ms: int = 0
    rate_limit_actions_per_min: int = 120
    circuit_breaker_enabled: bool = True
    circuit_breaker_max_noops: int = 3
    clipboard_preserve: bool = True
    release_modifiers_on_error: bool = True
    unicode_safe_input: bool = True
    windows_safe_type_fallback: bool = True
    type_interval_ms: int = 15
    skip_post_snapshot_in_macros: bool = True


@dataclass
class SecurityConfig:
    preset: str = "assist"  # observe | assist | full | custom
    dlp_secret_redaction: bool = True
    screenshot_password_blur: bool = True
    prompt_injection_fencing: bool = True
    risk_confirmation_enabled: bool = True
    require_oob_approval: bool = False
    kill_switch_hotkey: str = "Ctrl+Alt+Shift+Esc"
    protect_host_harness: bool = True
    denylist_processes: list[str] = field(
        default_factory=lambda: [
            "1password.exe",
            "1password",
            "bitwarden.exe",
            "bitwarden",
            "keepassxc.exe",
            "keepassxc",
            "credentialuibroker.exe",
        ]
    )
    high_risk_keywords: list[str] = field(
        default_factory=lambda: [
            "delete",
            "remove",
            "drop",
            "format",
            "overwrite",
            "purchase",
            "pay now",
            "place order",
            "send",
            "publish",
            "transfer",
        ]
    )
    window_lease_ttl_sec: int = 300
    audit_log_enabled: bool = True
    audit_ring_size: int = 200


@dataclass
class BackendsConfig:
    primary: str = "noca_standalone"  # noca_standalone | noca_lite | mock
    noca_url: str = "https://127.0.0.1:8000"
    noca_browser_url: str = ""
    noca_terminal_url: str = ""
    noca_token_env: str = "NOCA_SERVICE_TOKEN"
    noca_browser_token_env: str = "NOCA_BROWSER_TOKEN"
    noca_terminal_token_env: str = "NOCA_TERMINAL_TOKEN"
    noca_ca_cert: str = ""
    allow_self_signed_loopback: bool = False
    noca_controller_version: str = "v0.0.1"
    transport: str = "stdio"  # stdio | streamable_http
    http_host: str = "127.0.0.1"
    http_port: int = 8765
    http_bearer_token_env: str = "NOCA_MCP_HTTP_TOKEN"
    request_timeout_sec: int = 20

    def __post_init__(self) -> None:
        if not self.noca_browser_url:
            self.noca_browser_url = f"https://{self.http_host}:8001"
        if not self.noca_terminal_url:
            self.noca_terminal_url = f"https://{self.http_host}:8002"


@dataclass
class CapabilitiesConfig:
    desktop_enabled: bool = True  # NOCA Computer Controller (:8000) — desktop_state/act/visual/input/workflow
    browser_enabled: bool = True  # NOCA Browser Controller (:8001 CDP) — browser_bridge
    terminal_enabled: bool = True  # NOCA Terminal Controller (:8002) — terminal_exec


@dataclass
class AppConfig:
    capabilities: CapabilitiesConfig = field(default_factory=CapabilitiesConfig)
    parallelism: ParallelismConfig = field(default_factory=ParallelismConfig)
    perception: PerceptionConfig = field(default_factory=PerceptionConfig)
    execution: ExecutionConfig = field(default_factory=ExecutionConfig)
    security: SecurityConfig = field(default_factory=SecurityConfig)
    backends: BackendsConfig = field(default_factory=BackendsConfig)
    quirks: dict[str, dict[str, Any]] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _toml_value(val: Any) -> str:
    if isinstance(val, bool):
        return "true" if val else "false"
    if isinstance(val, (int, float)):
        return str(val)
    if isinstance(val, str):
        return json.dumps(val)
    if isinstance(val, list):
        return "[" + ", ".join(_toml_value(x) for x in val) + "]"
    return json.dumps(str(val))


def export_toml(cfg: AppConfig) -> str:
    """Serialize AppConfig to a clean, hot-reloadable TOML document (stdlib-only)."""
    data = cfg.to_dict()
    lines = [
        "# noca-desktop-mcp configuration (hot-reloaded live on save)",
        "# Generated/updated by noca-desktop-mcp studio or CLI.",
        "",
    ]
    for sec in (
        "capabilities",
        "parallelism",
        "perception",
        "execution",
        "security",
        "backends",
    ):
        section_dict = data.get(sec, {})
        if not isinstance(section_dict, dict):
            continue
        lines.append(f"[{sec}]")
        for k, v in section_dict.items():
            lines.append(f"{k} = {_toml_value(v)}")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


PROFILES: dict[str, dict[str, Any]] = {
    "deepseek-text": {
        "perception": {
            "vision_enabled": False,
            "semantic_tree_enabled": True,
            "ocr_fallback_enabled": True,
            "delta_diff_enabled": True,
        },
        "parallelism": {"mode": "parallel_stealth", "stop_policy": "explicit_only"},
    },
    "deepseek-vision": {
        "perception": {
            "vision_enabled": True,
            "som_overlay_enabled": True,
            "screenshot_max_edge_px": 1280,
            "delta_diff_enabled": True,
        },
        "parallelism": {"mode": "parallel_stealth", "stop_policy": "explicit_only"},
    },
    "gemini-neon": {
        "perception": {
            "vision_enabled": True,
            "som_overlay_enabled": True,
            "screenshot_max_edge_px": 1536,
            "delta_diff_enabled": True,
            "ocr_fallback_enabled": True,
        },
        "execution": {
            "micro_macros_enabled": True,
            "skip_post_snapshot_in_macros": True,
        },
        "parallelism": {"mode": "parallel_stealth", "stop_policy": "explicit_only"},
    },
    "claude-frontier": {
        "perception": {
            "vision_enabled": True,
            "som_overlay_enabled": True,
            "screenshot_max_edge_px": 1600,
        },
        "parallelism": {"mode": "parallel_stealth", "stop_policy": "explicit_only"},
    },
    "voice-fast": {
        "perception": {
            "delta_diff_enabled": True,
            "tree_max_nodes": 200,
            "screenshot_max_edge_px": 1024,
        },
        "execution": {
            "micro_macros_enabled": True,
            "wait_for_stable_ms": 150,
            "skip_post_snapshot_in_macros": True,
        },
        "parallelism": {"mode": "parallel_stealth", "stop_policy": "explicit_only"},
    },
    "ultra-lite": {
        "perception": {
            "vision_enabled": False,
            "som_overlay_enabled": False,
            "tree_max_nodes": 250,
            "delta_diff_enabled": True,
        },
        "parallelism": {"ghost_cursor_hud": False, "pip_preview_window": False},
        "security": {"audit_ring_size": 50},
    },
    "enterprise-locked": {
        "security": {
            "preset": "observe",
            "dlp_secret_redaction": True,
            "screenshot_password_blur": True,
            "prompt_injection_fencing": True,
            "risk_confirmation_enabled": True,
            "audit_log_enabled": True,
            "audit_ring_size": 500,
            "require_oob_approval": True,
        },
        "execution": {"rate_limit_actions_per_min": 60, "circuit_breaker_max_noops": 2},
    },
}


def _apply_section(target: Any, updates: dict[str, Any]) -> None:
    for key, value in updates.items():
        if hasattr(target, key):
            setattr(target, key, copy.deepcopy(value))


class ConfigManager:
    """Loads, merges, and hot-reloads TOML configs + quirks + runtime patches."""

    def __init__(
        self,
        config_path: str | Path | None = None,
        quirks_path: str | Path | None = None,
        profile: str | None = None,
        cli_overrides: dict[str, Any] | None = None,
    ) -> None:
        self._config_path = self._resolve_config_path(config_path)
        self._quirks_path = self._resolve_quirks_path(quirks_path)
        self._profile = profile
        self._cli_overrides = cli_overrides or {}
        self._runtime_overrides: dict[str, Any] = {}
        self._last_mtime: float = -1.0
        self._config = AppConfig()
        self.reload(force=True)

    @staticmethod
    def _resolve_config_path(explicit: str | Path | None) -> Path | None:
        if explicit:
            return Path(explicit)
        cwd_cfg = Path.cwd() / "noca-mcp.toml"
        if cwd_cfg.exists():
            return cwd_cfg
        home = Path.home()
        candidates: list[Path] = []
        if os.name == "nt" or os.environ.get("APPDATA"):
            appdata = os.environ.get("APPDATA", "").strip()
            if appdata:
                candidates.append(Path(appdata) / "noca-desktop-mcp" / "config.toml")
        xdg = os.environ.get("XDG_CONFIG_HOME", "").strip()
        if xdg:
            candidates.append(Path(xdg) / "noca-desktop-mcp" / "config.toml")
        candidates.append(
            home
            / "Library"
            / "Application Support"
            / "noca-desktop-mcp"
            / "config.toml"
        )
        candidates.append(home / ".config" / "noca-desktop-mcp" / "config.toml")
        for cand in candidates:
            if cand.exists():
                return cand
        return None

    @staticmethod
    def _resolve_quirks_path(explicit: str | Path | None) -> Path | None:
        if explicit:
            return Path(explicit)
        for candidate in [
            Path.cwd() / "quirks.json",
            Path(__file__).resolve().parents[2] / "quirks.json",
        ]:
            if candidate.exists():
                return candidate
        return None

    def reload(self, force: bool = False) -> AppConfig:
        mtime = -1.0
        if self._config_path and self._config_path.exists():
            mtime = self._config_path.stat().st_mtime
        if not force and mtime == self._last_mtime:
            return self._config

        cfg = AppConfig()

        # 1. Quirks file
        if self._quirks_path and self._quirks_path.exists():
            try:
                cfg.quirks.update(
                    json.loads(self._quirks_path.read_text(encoding="utf-8"))
                )
            except Exception:
                pass

        # 2. TOML file (./noca-mcp.toml or ~/.config/noca-desktop-mcp/config.toml)
        if self._config_path and self._config_path.exists():
            with self._config_path.open("rb") as fh:
                raw = tomllib.load(fh)
            self._merge_dict(cfg, raw)

        # 3. CLI profile flag (CLI flags take precedence over ./noca-mcp.toml)
        if self._profile and self._profile in PROFILES:
            self._merge_dict(cfg, PROFILES[self._profile])

        # 4. CLI overrides
        if self._cli_overrides:
            self._merge_dict(cfg, self._cli_overrides)

        # 5. Runtime overrides
        if self._runtime_overrides:
            self._merge_dict(cfg, self._runtime_overrides)

        self._config = cfg
        self._last_mtime = mtime
        return self._config

    @staticmethod
    def _merge_dict(cfg: AppConfig, data: dict[str, Any]) -> None:
        for section_name in (
            "capabilities",
            "parallelism",
            "perception",
            "execution",
            "security",
            "backends",
        ):
            section_data = data.get(section_name)
            if isinstance(section_data, dict):
                _apply_section(getattr(cfg, section_name), section_data)
        quirks = data.get("quirks")
        if isinstance(quirks, dict):
            for proc, qvals in quirks.items():
                if isinstance(qvals, dict):
                    cfg.quirks.setdefault(proc.lower(), {}).update(qvals)

    @property
    def current(self) -> AppConfig:
        return self.reload(force=False)

    def update_runtime(self, patch: dict[str, Any]) -> AppConfig:
        """Apply live runtime overrides (e.g. via desktop_config MCP tool)."""
        for k, v in patch.items():
            if isinstance(v, dict) and isinstance(self._runtime_overrides.get(k), dict):
                self._runtime_overrides[k].update(v)
            else:
                self._runtime_overrides[k] = copy.deepcopy(v)
        return self.reload(force=True)

    def get_quirk(self, process_name: str) -> dict[str, Any]:
        return self.current.quirks.get(process_name.lower(), {})
