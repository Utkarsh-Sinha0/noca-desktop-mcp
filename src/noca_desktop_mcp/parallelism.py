"""4-Level Parallelism Engine, Explicit-Stop Controller, Atomic Cross-Process Window Lease Scheduler,
Rate Limiter, and Repeat-State Circuit Breaker."""

from __future__ import annotations

import json
import os
import tempfile
import threading
import time
import uuid
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .config import ExecutionConfig, ParallelismConfig


@dataclass
class DispatchPlan:
    allowed: bool
    strategy: str  # focusless_semantic | monitor_partition | parallel_stealth_teleport | virtual_session | blocked
    reason: str = ""
    wait_idle_ms: int = 0
    restore_cursor: bool = False


class ParallelismController:
    """Coordinates human + multi-agent parallel work without cursor fighting."""

    def __init__(self, lease_file: str | Path | None = None) -> None:
        self._lock = threading.Lock()
        self._explicitly_stopped = False
        self._kill_switch_tripped = False
        self._last_human_input_ts: float = 0.0
        self._last_human_monitor: int = 0
        self._action_timestamps: deque[float] = deque()
        self._noop_streaks: dict[str, tuple[str, int]] = {}
        self._lease_path = Path(lease_file) if lease_file else Path(tempfile.gettempdir()) / "noca_desktop_mcp_leases.json"
        self._owned_leases: dict[tuple[str, str], float] = {}
        self._last_lease_mtime_ns: int = -1

    def trip_kill_switch(self) -> None:
        with self._lock:
            self._kill_switch_tripped = True

    def explicit_stop(self) -> None:
        with self._lock:
            self._explicitly_stopped = True

    def resume(self) -> None:
        with self._lock:
            self._explicitly_stopped = False
            self._kill_switch_tripped = False

    def record_human_input(self, monitor_index: int = 0) -> None:
        with self._lock:
            self._last_human_input_ts = time.time()
            self._last_human_monitor = monitor_index

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "kill_switch_tripped": self._kill_switch_tripped,
                "explicitly_stopped": self._explicitly_stopped,
                "last_human_input_age_ms": (
                    int((time.time() - self._last_human_input_ts) * 1000) if self._last_human_input_ts else None
                ),
                "last_human_monitor": self._last_human_monitor,
            }

    def check_rate_limit(self, e_cfg: ExecutionConfig) -> tuple[bool, str]:
        limit = e_cfg.rate_limit_actions_per_min
        if limit <= 0:
            return True, ""
        now = time.time()
        with self._lock:
            while self._action_timestamps and now - self._action_timestamps[0] > 60.0:
                self._action_timestamps.popleft()
            if len(self._action_timestamps) >= limit:
                return False, f"Rate limit exceeded ({limit} actions/min). Adjust execution.rate_limit_actions_per_min."
            self._action_timestamps.append(now)
        return True, ""

    def check_circuit_breaker(self, window_id: str, new_hash: str, e_cfg: ExecutionConfig) -> tuple[bool, str]:
        if not e_cfg.circuit_breaker_enabled:
            return True, ""
        with self._lock:
            prev_hash, streak = self._noop_streaks.get(window_id, ("", 0))
            if new_hash == prev_hash and new_hash:
                streak += 1
            else:
                streak = 0
            self._noop_streaks[window_id] = (new_hash, streak)
            if streak >= e_cfg.circuit_breaker_max_noops:
                return (
                    False,
                    f"Circuit breaker tripped: {streak} consecutive actions produced no UI change on window '{window_id}'.",
                )
        return True, ""

    def reset_circuit_breaker(self, window_id: str | None = None) -> None:
        with self._lock:
            if window_id is None:
                self._noop_streaks.clear()
            else:
                self._noop_streaks.pop(window_id, None)

    def plan_dispatch(
        self,
        *,
        is_semantic: bool,
        target_monitor: int,
        p_cfg: ParallelismConfig,
    ) -> DispatchPlan:
        with self._lock:
            if self._kill_switch_tripped:
                return DispatchPlan(False, "blocked", "KILL_SWITCH_ACTIVE: Resume explicitly before continuing.")
            if self._explicitly_stopped:
                return DispatchPlan(False, "blocked", "AGENT_STOPPED: User explicitly paused agent execution.")
            human_age_ms = (time.time() - self._last_human_input_ts) * 1000 if self._last_human_input_ts else 1e9
            human_mon = self._last_human_monitor

        if is_semantic and p_cfg.prefer_focusless_semantic:
            return DispatchPlan(True, "focusless_semantic", "Executing directly on accessibility control tree without moving cursor.")

        if p_cfg.mode == "virtual_session":
            return DispatchPlan(True, "virtual_session", "Executing inside isolated virtual display session (independent cursor).")

        if p_cfg.mode == "monitor_partition":
            if target_monitor in p_cfg.agent_monitors:
                if p_cfg.stop_policy == "yield_on_collision" and human_mon == target_monitor and human_age_ms < 1000:
                    return DispatchPlan(False, "blocked", "HUMAN_COLLISION_ON_AGENT_MONITOR")
                return DispatchPlan(True, "monitor_partition", f"Running freely on agent monitor {target_monitor}.")
            if p_cfg.stop_policy != "explicit_only" and human_age_ms < 1000:
                return DispatchPlan(False, "blocked", f"Target monitor {target_monitor} is in human zone and currently active.")

        if p_cfg.mode == "yield_to_human" or p_cfg.stop_policy == "yield_on_any_input":
            if human_age_ms < max(500, p_cfg.micro_idle_gap_ms):
                return DispatchPlan(False, "blocked", "HUMAN_OVERRIDE_ACTIVE: Yielding while human is actively using input.")

        wait_ms = 0
        if p_cfg.mode == "parallel_stealth" and human_age_ms < p_cfg.micro_idle_gap_ms:
            wait_ms = max(0, int(p_cfg.micro_idle_gap_ms - human_age_ms))

        return DispatchPlan(
            allowed=True,
            strategy="parallel_stealth_teleport",
            reason="Atomic pointer action with cursor/focus restore.",
            wait_idle_ms=wait_ms,
            restore_cursor=p_cfg.restore_cursor_and_focus,
        )

    def _read_leases(self) -> dict[str, dict[str, Any]]:
        if not self._lease_path.exists():
            return {}
        try:
            return json.loads(self._lease_path.read_text(encoding="utf-8"))
        except Exception:
            return {}

    def _write_leases_atomic(self, leases: dict[str, dict[str, Any]]) -> None:
        self._lease_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._lease_path.with_name(f".{self._lease_path.name}.{uuid.uuid4().hex}.tmp")
        tmp.write_text(json.dumps(leases), encoding="utf-8")
        os.replace(tmp, self._lease_path)

    def acquire_window_lease(self, window_id: str, owner_id: str, ttl_sec: int) -> tuple[bool, str]:
        now = time.time()
        key = (window_id, owner_id)
        with self._lock:
            cached_exp = self._owned_leases.get(key, 0.0)
            if cached_exp > now + (ttl_sec * 0.5):
                try:
                    st_mtime = self._lease_path.stat().st_mtime_ns
                except OSError:
                    st_mtime = -1
                if st_mtime != -1 and st_mtime == self._last_lease_mtime_ns:
                    return True, ""
            leases = {k: v for k, v in self._read_leases().items() if v.get("expires_at", 0) > now}
            existing = leases.get(window_id)
            if existing and existing.get("owner") != owner_id:
                return False, f"Window '{window_id}' is leased by another agent session ({existing['owner']})."
            exp = now + ttl_sec
            leases[window_id] = {"owner": owner_id, "pid": os.getpid(), "expires_at": exp}
            try:
                self._write_leases_atomic(leases)
                self._owned_leases[key] = exp
                self._last_lease_mtime_ns = self._lease_path.stat().st_mtime_ns
            except Exception:
                pass
        return True, ""

    def release_window_lease(self, window_id: str, owner_id: str) -> None:
        with self._lock:
            self._owned_leases.pop((window_id, owner_id), None)
            leases = self._read_leases()
            if leases.get(window_id, {}).get("owner") == owner_id:
                leases.pop(window_id, None)
                try:
                    self._write_leases_atomic(leases)
                    self._last_lease_mtime_ns = self._lease_path.stat().st_mtime_ns
                except Exception:
                    pass
