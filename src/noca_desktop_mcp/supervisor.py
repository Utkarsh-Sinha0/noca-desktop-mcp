"""Multi-Target Fleet Registry & Auto-Healing NOCA Controller Process Supervisor."""

from __future__ import annotations

import atexit
import subprocess
import threading
import time
from dataclasses import dataclass
from typing import Any

from .backend import DesktopBackend, NocaStandaloneBackend
from .config import AppConfig, BackendsConfig


@dataclass
class TargetProfile:
    target_id: str
    noca_url: str
    token_env: str = "NOCA_SERVICE_TOKEN"
    ca_cert: str = ""
    allow_self_signed_loopback: bool = False


class MultiTargetRegistry:
    """Routes tool calls across multiple physical PCs or VMs (e.g. 'default', 'linux-vm', 'mac-mini')."""

    def __init__(self, cfg_getter: Any, default_backend: DesktopBackend | None = None) -> None:
        self._cfg_getter = cfg_getter
        self._backends: dict[str, DesktopBackend] = {}
        self._profiles: dict[str, TargetProfile] = {}
        if default_backend is not None:
            self._backends["default"] = default_backend

    def register_target(self, profile: TargetProfile) -> None:
        self._profiles[profile.target_id] = profile

        def _scoped_cfg() -> AppConfig:
            base: AppConfig = self._cfg_getter()
            scoped = BackendsConfig(
                primary=base.backends.primary,
                noca_url=profile.noca_url,
                noca_token_env=profile.token_env,
                noca_ca_cert=profile.ca_cert,
                allow_self_signed_loopback=profile.allow_self_signed_loopback,
                request_timeout_sec=base.backends.request_timeout_sec,
            )
            return AppConfig(
                parallelism=base.parallelism,
                perception=base.perception,
                execution=base.execution,
                security=base.security,
                backends=scoped,
                quirks=base.quirks,
            )

        self._backends[profile.target_id] = NocaStandaloneBackend(_scoped_cfg)

    def get(self, target_id: str | None = None) -> DesktopBackend:
        tid = target_id or "default"
        if tid in self._backends:
            return self._backends[tid]
        if tid == "default":
            self._backends["default"] = NocaStandaloneBackend(self._cfg_getter)
            return self._backends["default"]
        raise KeyError(f"Unknown target '{tid}'. Registered targets: {sorted(self.list_targets())}")

    def list_targets(self) -> list[str]:
        keys = set(self._backends.keys()) | set(self._profiles.keys()) | {"default"}
        return sorted(keys)


class ControllerSupervisor:
    """Manages an optional local NOCA controller child process with auto-restart and guaranteed cleanup."""

    def __init__(self, command: list[str], max_restarts: int = 3) -> None:
        self._command = command
        self._max_restarts = max_restarts
        self._proc: subprocess.Popen[bytes] | None = None
        self._restarts = 0
        self._lock = threading.Lock()
        atexit.register(self.stop)

    @staticmethod
    def _close_pipes(proc: subprocess.Popen[bytes] | None) -> None:
        if proc and proc.stderr:
            try:
                proc.stderr.close()
            except Exception:
                pass

    def start(self) -> int:
        with self._lock:
            if self._proc and self._proc.poll() is None:
                return self._proc.pid
            self._close_pipes(self._proc)
            self._proc = subprocess.Popen(
                self._command,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return self._proc.pid

    def ensure_alive(self) -> dict[str, Any]:
        with self._lock:
            if self._proc is None:
                return {"running": False, "restarts": self._restarts}
            if self._proc.poll() is None:
                return {"running": True, "pid": self._proc.pid, "restarts": self._restarts}
            if self._restarts >= self._max_restarts:
                return {"running": False, "restarts": self._restarts, "error": "MAX_RESTARTS_EXCEEDED"}
            self._close_pipes(self._proc)
            self._restarts += 1
            time.sleep(min(2.0, 0.2 * self._restarts))
            self._proc = subprocess.Popen(
                self._command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
            )
            return {"running": True, "pid": self._proc.pid, "restarts": self._restarts, "recovered": True}

    def stop(self) -> None:
        with self._lock:
            if self._proc:
                if self._proc.poll() is None:
                    self._proc.terminate()
                    try:
                        self._proc.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        self._proc.kill()
                        self._proc.wait(timeout=2)
                self._close_pipes(self._proc)
            self._proc = None
