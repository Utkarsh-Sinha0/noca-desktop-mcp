"""Full hardened MCP JSON-RPC 2.0 Server (stdio + High-Concurrency Streamable HTTP) for noca-desktop-mcp.
Supports Multi-Target Fleet Routing, Fuzzy Semantic Targeting, Stage 2 OCR, Quadrant Zoom + Image Dedup,
and 2FA/CAPTCHA Human Handoff Auto-Resume."""

from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from . import __version__
from .approval import ApprovalGate
from .backend import DesktopBackend, WindowInfo
from .config import ConfigManager
from .controllers import CommitWal, NocaBrowserClient, NocaTerminalClient
from .doctor import run_doctor
from .gatekeeper import ActionGatekeeper
from .matcher import find_best_control
from .ocr import run_local_ocr
from .parallelism import DispatchPlan, ParallelismController
from .perception import SemanticPerceptionEngine
from .schemas import (
    RESOURCE_DEFINITIONS,
    TOOL_TO_CAPABILITY,
    filter_tools_for_capabilities,
)
from .security import SecurityBoundary
from .supervisor import MultiTargetRegistry, TargetProfile
from .trace_viewer import generate_trace_html
from .workflows import (
    RecipeManager,
    generate_bezier_points,
    scroll_until_match,
    validate_file_dialog_path,
    wait_for_human_handoff,
    wait_for_ui_stable,
)

MCP_PROTOCOL_VERSION = "2025-03-26"
MAX_HTTP_BODY_BYTES = 4 * 1024 * 1024


class NocaMcpServer:
    """Core JSON-RPC 2.0 MCP server wiring Config, Security, Perception, Parallelism, Multi-Target Fleet, and NOCA."""

    def __init__(
        self,
        config_manager: ConfigManager,
        backend: DesktopBackend | None = None,
        recipe_dir: str | None = None,
        lease_file: str | None = None,
    ) -> None:
        self.cfg_mgr = config_manager
        self.security = SecurityBoundary()
        state_dir = Path(lease_file).parent if lease_file else None
        self.approvals = ApprovalGate(state_dir=state_dir)
        self.gatekeeper = ActionGatekeeper(self.security, self.approvals)
        self.commit_wal = CommitWal(state_dir=state_dir)
        self.browser_client = NocaBrowserClient(lambda: self.cfg_mgr.current)
        self.terminal_client = NocaTerminalClient(lambda: self.cfg_mgr.current)
        self.perception = SemanticPerceptionEngine(self.security)
        self.parallelism = ParallelismController(lease_file=lease_file)
        self.recipes = RecipeManager(storage_dir=recipe_dir)
        self.targets = MultiTargetRegistry(
            lambda: self.cfg_mgr.current, default_backend=backend
        )
        self.session_id = f"mcp-{uuid.uuid4().hex[:8]}"
        self._window_cache: dict[str, dict[str, WindowInfo]] = {}

    @property
    def backend(self) -> DesktopBackend:
        return self.targets.get("default")

    def _get_backend(self, target: str | None = None) -> DesktopBackend:
        return self.targets.get(target)

    def _scope_win(self, target: str | None, window_id: str) -> str:
        return f"{target or 'default'}::{window_id}"

    def _tool_definitions(self) -> list[dict[str, Any]]:
        return filter_tools_for_capabilities(self.cfg_mgr.current.capabilities)

    def _capability_error(self, tool_name: str) -> dict[str, Any] | None:
        cap = TOOL_TO_CAPABILITY.get(tool_name)
        if not cap:
            return None
        caps = self.cfg_mgr.current.capabilities
        enabled_map = {
            "desktop": caps.desktop_enabled,
            "browser": caps.browser_enabled,
            "terminal": caps.terminal_enabled,
        }
        if not enabled_map.get(cap, True):
            return self._text_result(
                {
                    "ok": False,
                    "error": "CAPABILITY_DISABLED",
                    "capability": cap,
                    "tool": tool_name,
                    "message": (
                        f"{cap.title()} capability is disabled in config. "
                        f"Set [capabilities].{cap}_enabled = true or toggle it in `noca-desktop-mcp studio`."
                    ),
                },
                is_error=True,
            )
        return None

    def _resource_definitions(self) -> list[dict[str, Any]]:
        return RESOURCE_DEFINITIONS

    def _refresh_window_cache(self, target: str | None = None) -> list[WindowInfo]:
        tid = target or "default"
        wins = self._get_backend(tid).list_windows()
        self._window_cache[tid] = {w.window_id: w for w in wins}
        return wins

    def _get_window(
        self, window_id: str, target: str | None = None
    ) -> WindowInfo | None:
        tid = target or "default"
        if window_id not in self._window_cache.get(tid, {}):
            self._refresh_window_cache(tid)
        return self._window_cache.get(tid, {}).get(window_id)

    @staticmethod
    def _cached_state(
        backend: Any, window_id: str, lane: str = "semantic"
    ) -> str | None:
        getter = getattr(backend, "get_cached_state_id", None)
        if getter is None:
            return None
        try:
            return getter(window_id, lane=lane)
        except TypeError:
            return getter(window_id)

    def _text_result(
        self, payload: dict[str, Any], is_error: bool = False
    ) -> dict[str, Any]:
        return {
            "content": [
                {
                    "type": "text",
                    "text": json.dumps(payload, separators=(",", ":"), ensure_ascii=False),
                }
            ],
            "isError": is_error,
        }

    def _admit_mutation(
        self,
        *,
        window_id: str,
        target: str | None,
        is_semantic: bool,
    ) -> tuple[bool, dict[str, Any] | None, DispatchPlan | None, WindowInfo | None]:
        cfg = self.cfg_mgr.current
        self.security.audit_log.resize(cfg.security.audit_ring_size)

        allowed_preset, preset_msg = self.security.check_preset_allows_mutation(
            cfg.security
        )
        if not allowed_preset:
            return (
                False,
                {"ok": False, "error": "READ_ONLY_PRESET", "message": preset_msg},
                None,
                None,
            )

        win = self._get_window(window_id, target=target)
        target_mon = win.monitor if win else 0
        if win:
            blocked, reason = self.security.is_process_blocked(
                win.process_name, win.pid, cfg.security
            )
            if blocked:
                return (
                    False,
                    {"ok": False, "error": "PROCESS_BLOCKED", "message": reason},
                    None,
                    win,
                )

        scoped_id = self._scope_win(target, window_id)
        lease_ok, lease_msg = self.parallelism.acquire_window_lease(
            scoped_id, self.session_id, cfg.security.window_lease_ttl_sec
        )
        if not lease_ok:
            return (
                False,
                {"ok": False, "error": "WINDOW_LEASE_CONFLICT", "message": lease_msg},
                None,
                win,
            )

        rate_ok, rate_msg = self.parallelism.check_rate_limit(cfg.execution)
        if not rate_ok:
            return (
                False,
                {"ok": False, "error": "RATE_LIMITED", "message": rate_msg},
                None,
                win,
            )

        plan = self.parallelism.plan_dispatch(
            is_semantic=is_semantic, target_monitor=target_mon, p_cfg=cfg.parallelism
        )
        if not plan.allowed:
            return (
                False,
                {"ok": False, "error": "PARALLEL_BLOCKED", "message": plan.reason},
                plan,
                win,
            )

        return True, None, plan, win

    def _handle_desktop_state(self, args: dict[str, Any]) -> dict[str, Any]:
        cfg = self.cfg_mgr.current
        target = args.get("target")
        window_id = args.get("window_id")
        if not window_id:
            wins = self._refresh_window_cache(target)
            visible: list[dict[str, Any]] = []
            for w in wins:
                blocked, reason = self.security.is_process_blocked(
                    w.process_name, w.pid, cfg.security
                )
                safe_title, _ = self.security.redact_text(w.title, cfg.security)
                visible.append(
                    {
                        "window_id": w.window_id,
                        "title": safe_title,
                        "process_name": w.process_name,
                        "monitor": w.monitor,
                        "focused": w.focused,
                        "minimized": w.minimized,
                        "blocked": blocked,
                        "block_reason": reason if blocked else None,
                    }
                )
            return self._text_result(
                {"ok": True, "target": target or "default", "windows": visible}
            )

        win = self._get_window(window_id, target=target)
        if win:
            blocked, reason = self.security.is_process_blocked(
                win.process_name, win.pid, cfg.security
            )
            if blocked:
                return self._text_result(
                    {"ok": False, "error": "PROCESS_BLOCKED", "message": reason},
                    is_error=True,
                )

        backend = self._get_backend(target)
        snap = backend.snapshot_semantic(window_id)
        scoped_id = self._scope_win(target, window_id)
        compiled = self.perception.compile_tree(
            window_id=scoped_id,
            nodes=snap.nodes,
            p_cfg=cfg.perception,
            s_cfg=cfg.security,
            force_full=bool(args.get("force_full", False)),
        )
        fenced = self.security.fence_ui_payload(compiled.compact_text, cfg.security)
        return self._text_result(
            {
                "ok": True,
                "target": target or "default",
                "window_id": window_id,
                "state_id": snap.state_id,
                "is_diff": compiled.is_diff,
                "node_count": compiled.node_count,
                "tree_hash": compiled.tree_hash,
                "redacted_secret_types": compiled.redacted_types,
                "ui": fenced,
            }
        )

    def _execute_single_semantic(
        self,
        *,
        target: str | None,
        window_id: str,
        box_id: int | None,
        ref: str | None,
        target_name: str | None,
        target_role: str | None,
        action: str,
        text: str | None,
        confirm_high_risk: bool,
        approval_token: str | None = None,
        skip_post_snapshot: bool = False,
    ) -> dict[str, Any]:
        cfg = self.cfg_mgr.current
        admitted, err_payload, plan, win = self._admit_mutation(
            window_id=window_id, target=target, is_semantic=True
        )
        if not admitted or plan is None:
            return err_payload or {"ok": False, "error": "ADMISSION_DENIED"}

        backend = self._get_backend(target)
        scoped_id = self._scope_win(target, window_id)
        proc = win.process_name if win else ""

        box_entry = (
            self.perception.resolve_box(scoped_id, box_id)
            if box_id is not None
            else None
        )
        fuzzy_match_info = None
        cached_role_used = False
        if not box_entry and not ref and target_name:
            # Fast path: match against cached semantic tree + state_id first (stale-target retry below handles drift).
            cached_map = self.perception.get_box_map(scoped_id)
            has_cached_state = bool(self._cached_state(backend, window_id, lane="semantic"))
            if cached_map and has_cached_state:
                cached_cands = find_best_control(
                    box_map=cached_map,
                    target_name=target_name,
                    target_role=target_role or "",
                    required_action=action,
                )
                if cached_cands:
                    best = cached_cands[0]
                    box_entry = best.entry
                    fuzzy_match_info = {
                        "matched": best.name,
                        "score": best.score,
                        "reason": f"{best.reason}_cached",
                    }
            if not box_entry:
                snap_init = backend.snapshot_semantic(window_id)
                self.perception.compile_tree(
                    window_id=scoped_id,
                    nodes=snap_init.nodes,
                    p_cfg=cfg.perception,
                    s_cfg=cfg.security,
                    force_full=True,
                )
                candidates = find_best_control(
                    box_map=self.perception.get_box_map(scoped_id),
                    target_name=target_name,
                    target_role=target_role or "",
                    required_action=action,
                )
                if candidates:
                    best = candidates[0]
                    box_entry = best.entry
                    fuzzy_match_info = {
                        "matched": best.name,
                        "score": best.score,
                        "reason": best.reason,
                    }
        if not box_entry and not ref and not target_name and target_role:
            # Keep-alive cached-role targeting: reuse the last observed semantic tree and cached
            # state_id (chained via successor state IDs) without paying a fresh snapshot.
            cached_map = self.perception.get_box_map(scoped_id)
            if cached_map:
                role_cands = find_best_control(
                    box_map=cached_map,
                    target_name="",
                    target_role=target_role,
                    required_action=action,
                )
                if role_cands:
                    best = role_cands[0]
                    box_entry = best.entry
                    cached_role_used = True
                    fuzzy_match_info = {
                        "matched": best.name,
                        "score": best.score,
                        "reason": "cached_role_keepalive",
                    }

        resolved_ref = ref or (box_entry.get("ref", "") if box_entry else "")
        target_label = box_entry["name"] if box_entry else (target_name or "")
        resolved_role = box_entry["role"] if box_entry else (target_role or "")
        ocr_bounds = (
            box_entry.get("bounds")
            if (
                box_entry
                and not resolved_ref
                and isinstance(box_entry.get("bounds"), dict)
            )
            else None
        )
        if not resolved_ref and not ocr_bounds:
            return {
                "ok": False,
                "error": "MISSING_REF",
                "message": "Provide a valid box_id, ref, or target_name.",
            }

        allowed, risk, risk_err = self.gatekeeper.check_high_risk(
            window_id=window_id,
            action=action,
            ref=resolved_ref or str(box_id or ""),
            target_label=target_label,
            confirm_high_risk=confirm_high_risk,
            approval_token=approval_token,
            cfg=cfg.security,
        )
        if not allowed and risk_err is not None:
            return risk_err

        wal_tx_id = (
            self.commit_wal.begin(
                tool="desktop_act",
                target=proc or window_id,
                summary=f"{action}:{target_label or resolved_ref}",
            )
            if risk == "high"
            else None
        )

        if ocr_bounds is not None:
            # Visual-lane actions (OCR box clicks, typing) need a visual observation state_id.
            state_id = self._cached_state(backend, window_id, lane="visual")
            if not state_id and hasattr(backend, "ensure_visual_state"):
                state_id = backend.ensure_visual_state(window_id, max_age_ms=0)
            if not state_id:
                snap = backend.snapshot_semantic(window_id)
                state_id = snap.state_id
            cx = int(ocr_bounds.get("x", 0) + ocr_bounds.get("w", 0) / 2)
            cy = int(ocr_bounds.get("y", 0) + ocr_bounds.get("h", 0) / 2)
            res = backend.pointer_action(
                state_id=state_id,
                action="click",
                x=cx,
                y=cy,
                button="left",
                idempotency_key=str(uuid.uuid4()),
            )
            if res.ok and text:
                res = backend.keyboard_action(
                    state_id=state_id,
                    text=text,
                    idempotency_key=str(uuid.uuid4()),
                )
        else:
            state_id = self._cached_state(backend, window_id, lane="semantic")
            if not state_id:
                snap = backend.snapshot_semantic(window_id)
                state_id = snap.state_id
            res = backend.semantic_action(
                window_id=window_id,
                state_id=state_id,
                ref=resolved_ref,
                action=action,
                text=text,
                idempotency_key=str(uuid.uuid4()),
            )

        if (
            not res.ok
            and res.status == "ttl_expired"
            and cfg.execution.auto_refresh_on_ttl_expiry
        ):
            if ocr_bounds is not None:
                if hasattr(backend, "ensure_visual_state"):
                    fresh_sid = backend.ensure_visual_state(window_id, max_age_ms=0)
                else:
                    fresh_sid = backend.screenshot(window_id)[1]
                cx = int(ocr_bounds.get("x", 0) + ocr_bounds.get("w", 0) / 2)
                cy = int(ocr_bounds.get("y", 0) + ocr_bounds.get("h", 0) / 2)
                res = backend.pointer_action(
                    state_id=fresh_sid,
                    action="click",
                    x=cx,
                    y=cy,
                    button="left",
                    idempotency_key=str(uuid.uuid4()),
                )
            else:
                fresh = backend.snapshot_semantic(window_id)
                res = backend.semantic_action(
                    window_id=window_id,
                    state_id=fresh.state_id,
                    ref=resolved_ref,
                    action=action,
                    text=text,
                    idempotency_key=str(uuid.uuid4()),
                )

        # Stale/gone state-scoped target after an out-of-band UI change: re-observe and re-match fuzzy targets once.
        stale_target_codes = {
            "TARGET_GONE",
            "STATE_STALE",
            "STATE_EXPIRED",
            "TARGET_AMBIGUOUS",
            "STATE_ERROR",
        }
        if (
            not res.ok
            and ocr_bounds is None
            and (target_name or cached_role_used)
            and str(res.error_code or "").upper() in stale_target_codes
        ):
            snap_retry = backend.snapshot_semantic(window_id)
            retry_compiled = self.perception.compile_tree(
                window_id=scoped_id,
                nodes=snap_retry.nodes,
                p_cfg=cfg.perception,
                s_cfg=cfg.security,
                force_full=True,
            )
            retry_cands = find_best_control(
                box_map=retry_compiled.box_map,
                target_name=target_name or "",
                target_role=target_role or "",
                required_action=action,
            )
            if retry_cands:
                best_retry = retry_cands[0]
                box_entry = best_retry.entry
                resolved_ref = best_retry.ref
                fuzzy_match_info = {
                    "matched": best_retry.name,
                    "score": best_retry.score,
                    "reason": best_retry.reason,
                }
                res = backend.semantic_action(
                    window_id=window_id,
                    state_id=snap_retry.state_id,
                    ref=resolved_ref,
                    action=action,
                    text=text,
                    idempotency_key=str(uuid.uuid4()),
                )

        if cfg.execution.action_delay_ms > 0:
            time.sleep(cfg.execution.action_delay_ms / 1000.0)

        if wal_tx_id:
            self.commit_wal.finish(wal_tx_id, ok=res.ok, detail=res.status)

        if skip_post_snapshot and res.ok:
            after_sid = res.successor_state_id or state_id
            if box_entry:
                self.recipes.record_step(
                    action=action,
                    target_name=target_label,
                    target_role=resolved_role,
                    text=text,
                )
            if cfg.security.audit_log_enabled:
                self.security.audit_log.append(
                    tool="desktop_act",
                    target_window=proc or window_id,
                    args_summary={
                        "action": action,
                        "target": target_label or resolved_ref,
                        "skip_post_snapshot": True,
                    },
                    before_state_id=state_id,
                    after_state_id=after_sid,
                    status=res.status,
                )
            out_fast: dict[str, Any] = {
                "ok": True,
                "target": target or "default",
                "status": res.status,
                "dispatch_strategy": plan.strategy,
                "state_id": after_sid,
                "post_snapshot_skipped": True,
            }
            if fuzzy_match_info:
                out_fast["fuzzy_match"] = fuzzy_match_info
            return out_fast

        post_snap = backend.snapshot_semantic(window_id)
        post_compiled = self.perception.compile_tree(
            window_id=scoped_id,
            nodes=post_snap.nodes,
            p_cfg=cfg.perception,
            s_cfg=cfg.security,
        )

        cb_ok, cb_msg = self.parallelism.check_circuit_breaker(
            scoped_id, post_compiled.tree_hash, cfg.execution
        )
        if res.ok and box_entry:
            self.recipes.record_step(
                action=action,
                target_name=target_label,
                target_role=resolved_role,
                text=text,
            )

        if cfg.security.audit_log_enabled:
            self.security.audit_log.append(
                tool="desktop_act",
                target_window=proc or window_id,
                args_summary={"action": action, "target": target_label or resolved_ref},
                before_state_id=state_id,
                after_state_id=post_snap.state_id,
                status=res.status,
            )

        out: dict[str, Any] = {
            "ok": res.ok and cb_ok,
            "target": target or "default",
            "status": res.status,
            "dispatch_strategy": plan.strategy,
            "state_id": post_snap.state_id,
            "is_diff": post_compiled.is_diff,
            "ui_diff": self.security.fence_ui_payload(
                post_compiled.compact_text, cfg.security
            ),
        }
        if fuzzy_match_info:
            out["fuzzy_match"] = fuzzy_match_info
        if not res.ok:
            out["error"] = res.error_code or res.status.upper()
            out["message"] = res.message
        if not cb_ok:
            out["circuit_breaker"] = cb_msg
        return out

    def _handle_desktop_act(self, args: dict[str, Any]) -> dict[str, Any]:
        cfg = self.cfg_mgr.current
        target = args.get("target")
        window_id = str(args["window_id"])
        steps = args.get("steps")
        if steps:
            if not cfg.execution.micro_macros_enabled:
                return self._text_result(
                    {"ok": False, "error": "MACROS_DISABLED"}, is_error=True
                )
            if len(steps) > cfg.execution.max_macro_steps:
                return self._text_result(
                    {
                        "ok": False,
                        "error": "MACRO_TOO_LONG",
                        "max_steps": cfg.execution.max_macro_steps,
                    },
                    is_error=True,
                )
            # Fast path: atomic single-HTTP-transaction batch when all steps are
            # low-risk, ref-addressed semantic actions on a batch-capable backend.
            backend = self._get_backend(target)
            if (
                hasattr(backend, "semantic_action_batch")
                and len(steps) >= 2
                and all(st.get("ref") and st.get("action") for st in steps)
            ):
                admitted, err_payload, plan, win = self._admit_mutation(
                    window_id=window_id, target=target, is_semantic=True
                )
                if not admitted or plan is None:
                    return self._text_result(
                        err_payload or {"ok": False, "error": "ADMISSION_DENIED"},
                        is_error=True,
                    )
                all_low_risk = all(
                    self.security.classify_action_risk(
                        action_name=str(st["action"]),
                        target_label=str(st.get("target_name") or st.get("ref") or ""),
                        cfg=cfg.security,
                    )[0]
                    != "high"
                    for st in steps
                )
                if all_low_risk:
                    state_id = self._cached_state(backend, window_id, lane="semantic")
                    if not state_id:
                        state_id = backend.snapshot_semantic(window_id).state_id
                    b_res = backend.semantic_action_batch(
                        window_id=window_id,
                        state_id=state_id,
                        actions=steps,
                    )
                    if b_res.ok:
                        scoped_id = self._scope_win(target, window_id)
                        proc = win.process_name if win else ""
                        explicit_skip = bool(args.get("skip_post_snapshot", False))
                        if explicit_skip:
                            after_sid = b_res.successor_state_id or state_id
                            last_r = {
                                "ok": True,
                                "target": target or "default",
                                "status": b_res.status,
                                "dispatch_strategy": plan.strategy,
                                "state_id": after_sid,
                                "post_snapshot_skipped": True,
                                "atomic_batch": True,
                            }
                        else:
                            post_snap = backend.snapshot_semantic(window_id)
                            post_compiled = self.perception.compile_tree(
                                window_id=scoped_id,
                                nodes=post_snap.nodes,
                                p_cfg=cfg.perception,
                                s_cfg=cfg.security,
                            )
                            after_sid = post_snap.state_id
                            last_r = {
                                "ok": True,
                                "target": target or "default",
                                "status": b_res.status,
                                "dispatch_strategy": plan.strategy,
                                "state_id": after_sid,
                                "is_diff": post_compiled.is_diff,
                                "ui_diff": self.security.fence_ui_payload(
                                    post_compiled.compact_text, cfg.security
                                ),
                                "atomic_batch": True,
                            }
                        if cfg.security.audit_log_enabled:
                            self.security.audit_log.append(
                                tool="desktop_act",
                                target_window=proc or window_id,
                                args_summary={"atomic_batch_steps": len(steps)},
                                before_state_id=state_id,
                                after_state_id=after_sid,
                                status=b_res.status,
                            )
                        return self._text_result(
                            {
                                "ok": True,
                                "atomic_batch": True,
                                "completed_steps": len(steps),
                                "results": [
                                    {
                                        "step": i,
                                        "ok": True,
                                        "status": b_res.status,
                                        "error": None,
                                    }
                                    for i in range(len(steps))
                                ],
                                "last": last_r,
                            }
                        )

            results = []
            last_r: dict[str, Any] = {}
            skip_mid = bool(cfg.execution.skip_post_snapshot_in_macros)
            explicit_skip = bool(args.get("skip_post_snapshot", False))
            for idx, st in enumerate(steps):
                is_last = idx == len(steps) - 1
                last_r = self._execute_single_semantic(
                    target=target,
                    window_id=window_id,
                    box_id=st.get("box_id"),
                    ref=st.get("ref"),
                    target_name=st.get("target_name"),
                    target_role=st.get("target_role"),
                    action=st["action"],
                    text=st.get("text"),
                    confirm_high_risk=bool(args.get("confirm_high_risk", False)),
                    approval_token=args.get("approval_token"),
                    skip_post_snapshot=explicit_skip or (skip_mid and not is_last),
                )
                results.append(
                    {
                        "step": idx,
                        "ok": last_r["ok"],
                        "status": last_r.get("status"),
                        "error": last_r.get("error"),
                    }
                )
                if not last_r["ok"]:
                    return self._text_result(
                        {
                            "ok": False,
                            "stopped_at_step": idx,
                            "results": results,
                            "last": last_r,
                        },
                        is_error=True,
                    )
            return self._text_result(
                {
                    "ok": True,
                    "completed_steps": len(steps),
                    "results": results,
                    "last": last_r,
                }
            )

        res = self._execute_single_semantic(
            target=target,
            window_id=window_id,
            box_id=args.get("box_id"),
            ref=args.get("ref"),
            target_name=args.get("target_name"),
            target_role=args.get("target_role"),
            action=str(args.get("action", "press")),
            text=args.get("text"),
            confirm_high_risk=bool(args.get("confirm_high_risk", False)),
            approval_token=args.get("approval_token"),
            skip_post_snapshot=bool(args.get("skip_post_snapshot", False)),
        )
        return self._text_result(res, is_error=not res["ok"])

    def _handle_desktop_visual(self, args: dict[str, Any]) -> dict[str, Any]:
        cfg = self.cfg_mgr.current
        target = args.get("target")
        window_id = args.get("window_id") or ""
        scoped_id = self._scope_win(target, window_id)
        mode = str(args.get("mode", "screenshot"))
        backend = self._get_backend(target)

        if mode == "ocr":
            if not cfg.perception.ocr_fallback_enabled:
                return self._text_result(
                    {"ok": False, "error": "OCR_DISABLED"}, is_error=True
                )
            raw, state_id = backend.screenshot(window_id or None)
            if not raw:
                return self._text_result(
                    {
                        "ok": False,
                        "error": "SCREENSHOT_FAILED",
                        "message": f"NOCA controller returned no screenshot bytes for window '{window_id}' (window may be minimized, occluded on a negative-origin display, or unsupported by the capture backend).",
                    },
                    is_error=True,
                )
            boxes, provider = run_local_ocr(raw, engine=cfg.perception.ocr_engine)
            registered = self.perception.register_ocr_boxes(
                scoped_id, boxes, cfg.security
            )
            return self._text_result(
                {
                    "ok": True,
                    "mode": "ocr",
                    "provider": provider,
                    "state_id": state_id,
                    "boxes": registered,
                }
            )

        if not cfg.perception.vision_enabled:
            return self._text_result(
                {
                    "ok": False,
                    "error": "VISION_DISABLED",
                    "message": "perception.vision_enabled is false (text-only profile). Use desktop_state or desktop_visual(mode='ocr').",
                },
                is_error=True,
            )

        raw, state_id = backend.screenshot(window_id or None)
        if not raw:
            return self._text_result(
                {
                    "ok": False,
                    "error": "SCREENSHOT_FAILED",
                    "message": f"NOCA controller returned no screenshot bytes for window '{window_id}' (window may be minimized, occluded on a negative-origin display, or unsupported by the capture backend).",
                },
                is_error=True,
            )
        b64, mime, meta = self.perception.process_screenshot(
            raw_bytes=raw,
            window_id=scoped_id,
            p_cfg=cfg.perception,
            s_cfg=cfg.security,
            quadrant=args.get("quadrant"),
            crop=args.get("crop"),
            force=bool(args.get("force", False)),
        )
        if b64 is None:
            return self._text_result(
                {"ok": True, "window_id": window_id, "state_id": state_id, **meta}
            )
        return {
            "content": [
                {
                    "type": "text",
                    "text": json.dumps(
                        {
                            "ok": True,
                            "window_id": window_id,
                            "state_id": state_id,
                            **meta,
                        }
                    ),
                },
                {"type": "image", "data": b64, "mimeType": mime},
            ],
            "isError": False,
        }

    def _handle_desktop_input(self, args: dict[str, Any]) -> dict[str, Any]:
        cfg = self.cfg_mgr.current
        target = args.get("target")
        window_id = str(args["window_id"])
        kind = str(args["kind"])

        admitted, err_payload, plan, win = self._admit_mutation(
            window_id=window_id, target=target, is_semantic=False
        )
        if not admitted or plan is None:
            return self._text_result(
                err_payload or {"ok": False, "error": "ADMISSION_DENIED"}, is_error=True
            )

        proc = win.process_name if win else ""
        risk, risk_reason = self.security.classify_action_risk(
            action_name=kind, keys=str(args.get("keys") or ""), cfg=cfg.security
        )
        if risk == "high" and not args.get("confirm_high_risk", False):
            return self._text_result(
                {
                    "ok": False,
                    "error": "HIGH_RISK_CONFIRMATION_REQUIRED",
                    "message": risk_reason,
                },
                is_error=True,
            )

        if plan.wait_idle_ms > 0:
            time.sleep(plan.wait_idle_ms / 1000.0)

        backend = self._get_backend(target)
        scoped_id = self._scope_win(target, window_id)
        quirk = self.cfg_mgr.get_quirk(proc)
        if hasattr(backend, "ensure_visual_state"):
            state_id = backend.ensure_visual_state(window_id)
        else:
            state_id = (
                self._cached_state(backend, window_id, lane="visual")
                or backend.snapshot_semantic(window_id).state_id
            )

        if kind in {"click", "double_click"}:
            x, y = args.get("x"), args.get("y")
            if args.get("box_id") is not None:
                b = self.perception.resolve_box(scoped_id, int(args["box_id"]))
                if b and isinstance(b.get("bounds"), dict):
                    x = int(b["bounds"]["x"] + b["bounds"]["w"] / 2)
                    y = int(b["bounds"]["y"] + b["bounds"]["h"] / 2)
            if x is None or y is None:
                return self._text_result(
                    {"ok": False, "error": "MISSING_COORDS"}, is_error=True
                )
            res = backend.pointer_action(
                state_id=state_id,
                action=kind,
                x=int(x),
                y=int(y),
                hover_first=bool(quirk.get("hover_before_click", False)),
                restore_cursor=plan.restore_cursor,
            )
        elif kind == "drag":
            if any(args.get(k) is None for k in ("x", "y", "to_x", "to_y")):
                return self._text_result(
                    {"ok": False, "error": "MISSING_DRAG_COORDS"}, is_error=True
                )
            pts = generate_bezier_points(
                int(args["x"]),
                int(args["y"]),
                int(args["to_x"]),
                int(args["to_y"]),
                steps=int(quirk.get("drag_step_count", 10)),
            )
            res = backend.drag_sequence(
                state_id=state_id, points=pts, restore_cursor=plan.restore_cursor
            )
            if cfg.security.audit_log_enabled:
                self.security.audit_log.append(
                    tool="desktop_input",
                    target_window=proc or window_id,
                    args_summary={"kind": "drag", "points": len(pts)},
                    before_state_id=state_id,
                    after_state_id=res.successor_state_id,
                    status=res.status,
                )
            return self._text_result(
                {
                    "ok": res.ok,
                    "status": res.status,
                    "bezier_points": len(pts),
                    "dispatch_strategy": plan.strategy,
                    "message": res.message,
                },
                is_error=not res.ok,
            )
        elif kind in {"type", "keys"}:
            res = backend.keyboard_action(
                state_id=state_id,
                text=args.get("text") if kind == "type" else None,
                keys=args.get("keys") if kind == "keys" else None,
            )
        else:
            return self._text_result(
                {"ok": False, "error": "UNSUPPORTED_KIND"}, is_error=True
            )

        if cfg.security.audit_log_enabled:
            self.security.audit_log.append(
                tool="desktop_input",
                target_window=proc or window_id,
                args_summary={"kind": kind},
                before_state_id=state_id,
                after_state_id=res.successor_state_id,
                status=res.status,
            )
        return self._text_result(
            {
                "ok": res.ok,
                "status": res.status,
                "dispatch_strategy": plan.strategy,
                "message": res.message,
            },
            is_error=not res.ok,
        )

    def _handle_desktop_workflow(self, args: dict[str, Any]) -> dict[str, Any]:
        cfg = self.cfg_mgr.current
        target = args.get("target")
        backend = self._get_backend(target)
        op = str(args["op"])
        if op == "scroll_until":
            res = scroll_until_match(
                window_id=str(args["window_id"]),
                pattern=str(args["pattern"]),
                direction=str(args.get("direction", "down")),
                max_scrolls=int(args.get("max_scrolls", 15)),
                backend=backend,
                perception=self.perception,
                cfg=cfg,
            )
            return self._text_result(res, is_error=not res.get("ok", False))
        if op == "wait_for_stable":
            res = wait_for_ui_stable(
                window_id=str(args["window_id"]),
                settle_ms=int(args.get("settle_ms", cfg.execution.wait_for_stable_ms)),
                timeout_ms=int(args.get("timeout_ms", 5000)),
                backend=backend,
                perception=self.perception,
                cfg=cfg,
            )
            return self._text_result(res)
        if op == "handoff_wait":
            res = wait_for_human_handoff(
                window_id=str(args["window_id"]),
                reason=str(args.get("reason", "Complete 2FA / CAPTCHA")),
                resume_pattern=str(args["resume_pattern"]),
                timeout_ms=int(args.get("timeout_ms", 60000)),
                backend=backend,
                perception=self.perception,
                cfg=cfg,
            )
            return self._text_result(res, is_error=not res.get("ok", False))
        if op == "file_dialog_validate":
            ok, detail = validate_file_dialog_path(
                str(args["file_path"]), str(args.get("dialog_mode", "open"))
            )
            return self._text_result(
                {
                    "ok": ok,
                    "resolved_path": detail if ok else None,
                    "error": None if ok else detail,
                },
                is_error=not ok,
            )
        if op == "record_start":
            win = self._get_window(str(args.get("window_id", "")), target=target)
            self.recipes.start_recording(
                str(args["recipe_name"]), win.process_name if win else ""
            )
            return self._text_result({"ok": True, "recording": args["recipe_name"]})
        if op == "record_stop":
            saved = self.recipes.stop_and_save()
            return self._text_result(
                {
                    "ok": saved is not None,
                    "recipe": saved.name if saved else None,
                    "steps": len(saved.steps) if saved else 0,
                }
            )
        if op == "replay":
            res = self.recipes.replay(
                name=str(args["recipe_name"]),
                window_id=str(args["window_id"]),
                params=args.get("params") or {},
                backend=backend,
                perception=self.perception,
                cfg=cfg,
            )
            return self._text_result(res, is_error=not res.get("ok", False))
        if op == "export_trace":
            out = generate_trace_html(
                self.security.audit_log.recent(200),
                str(args.get("output_path", "noca-trace.html")),
            )
            return self._text_result(
                {
                    "ok": True,
                    "trace_html": str(out),
                    "chain_valid": self.security.audit_log.verify_chain(),
                }
            )
        return self._text_result(
            {"ok": False, "error": f"Unknown workflow op: {op}"}, is_error=True
        )

    def _handle_desktop_control(self, args: dict[str, Any]) -> dict[str, Any]:
        op = str(args["op"])
        if op == "explicit_stop":
            self.parallelism.explicit_stop()
            return self._text_result({"ok": True, "status": self.parallelism.status()})
        if op == "resume":
            self.parallelism.resume()
            return self._text_result({"ok": True, "status": self.parallelism.status()})
        if op == "trip_kill_switch":
            self.parallelism.trip_kill_switch()
            return self._text_result({"ok": True, "status": self.parallelism.status()})
        if op == "status":
            return self._text_result(
                {
                    "ok": True,
                    "status": self.parallelism.status(),
                    "targets": self.targets.list_targets(),
                }
            )
        if op == "config_get":
            return self._text_result(
                {"ok": True, "config": self.cfg_mgr.current.to_dict()}
            )
        if op == "config_patch":
            updated = self.cfg_mgr.update_runtime(args.get("patch") or {})
            return self._text_result({"ok": True, "config": updated.to_dict()})
        if op == "target_register":
            prof = TargetProfile(
                target_id=str(args["target_id"]),
                noca_url=str(args["noca_url"]),
                token_env=str(args.get("token_env", "NOCA_SERVICE_TOKEN")),
                ca_cert=str(args.get("ca_cert", "")),
            )
            self.targets.register_target(prof)
            return self._text_result(
                {
                    "ok": True,
                    "registered": prof.target_id,
                    "targets": self.targets.list_targets(),
                }
            )
        if op == "target_list":
            return self._text_result(
                {"ok": True, "targets": self.targets.list_targets()}
            )
        return self._text_result(
            {"ok": False, "error": f"Unknown op: {op}"}, is_error=True
        )

    def _handle_browser_bridge(self, args: dict[str, Any]) -> dict[str, Any]:
        cfg = self.cfg_mgr.current
        op = str(args.get("op", "health"))
        if (
            op not in {"health", "snapshot", "tabs", "console"}
            and cfg.security.preset == "observe"
        ):
            return self._text_result(
                {
                    "ok": False,
                    "error": "OBSERVE_ONLY_PRESET",
                    "message": "Browser mutations blocked under observe preset.",
                },
                is_error=True,
            )
        res = self.browser_client.execute(op, args)
        redacted, kinds = self.gatekeeper.redact_recursive(res, cfg.security)
        if isinstance(redacted, dict) and kinds:
            redacted["redacted_secret_types"] = sorted(set(kinds))
        if cfg.security.audit_log_enabled:
            self.security.audit_log.append(
                tool="browser_bridge",
                target_window="browser:8001",
                args_summary={"op": op, "url": str(args.get("url") or "")[:120]},
                before_state_id=None,
                after_state_id=None,
                status="executed" if res.get("ok") else str(res.get("error", "error")),
            )
        return self._text_result(
            redacted if isinstance(redacted, dict) else {"ok": True, "data": redacted},
            is_error=not bool(res.get("ok")),
        )

    def _handle_terminal_exec(self, args: dict[str, Any]) -> dict[str, Any]:
        cfg = self.cfg_mgr.current
        op = str(args.get("op", "health"))
        if op in {"run", "write_file"} and cfg.security.preset == "observe":
            return self._text_result(
                {
                    "ok": False,
                    "error": "OBSERVE_ONLY_PRESET",
                    "message": "Terminal mutations blocked under observe preset.",
                },
                is_error=True,
            )
        cmd_or_path = str(args.get("command") or args.get("path") or "")
        if op in {"run", "write_file"}:
            allowed, _, risk_err = self.gatekeeper.check_high_risk(
                window_id="terminal:8002",
                action=op,
                ref=op,
                target_label=cmd_or_path[:120],
                confirm_high_risk=bool(args.get("confirm_high_risk", False)),
                approval_token=args.get("approval_token"),
                cfg=cfg.security,
            )
            if not allowed and risk_err is not None:
                return self._text_result(risk_err, is_error=True)
        wal_tx_id = (
            self.commit_wal.begin(
                tool="terminal_exec",
                target="terminal:8002",
                summary=f"{op}:{cmd_or_path[:120]}",
            )
            if op in {"run", "write_file"}
            else None
        )
        res = self.terminal_client.execute(op, args)
        if wal_tx_id:
            self.commit_wal.finish(
                wal_tx_id, ok=bool(res.get("ok")), detail=str(res.get("error") or "ok")
            )
        redacted, kinds = self.gatekeeper.redact_recursive(res, cfg.security)
        if isinstance(redacted, dict) and kinds:
            redacted["redacted_secret_types"] = sorted(set(kinds))
        if cfg.security.audit_log_enabled:
            self.security.audit_log.append(
                tool="terminal_exec",
                target_window="terminal:8002",
                args_summary={"op": op, "target": cmd_or_path[:120]},
                before_state_id=None,
                after_state_id=None,
                status="executed" if res.get("ok") else str(res.get("error", "error")),
            )
        return self._text_result(
            redacted if isinstance(redacted, dict) else {"ok": True, "data": redacted},
            is_error=not bool(res.get("ok")),
        )

    def handle_jsonrpc(self, msg: Any) -> dict[str, Any] | None:
        if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
            return {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32600, "message": "Invalid JSON-RPC 2.0 request"},
            }
        method = msg.get("method")
        req_id = msg.get("id")
        params = msg.get("params") or {}

        if method == "notifications/initialized":
            return None
        if method == "ping":
            return {"jsonrpc": "2.0", "id": req_id, "result": {}}
        if method == "initialize":
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": MCP_PROTOCOL_VERSION,
                    "capabilities": {
                        "tools": {"listChanged": False},
                        "resources": {"subscribe": False, "listChanged": False},
                    },
                    "serverInfo": {"name": "noca-desktop-mcp", "version": __version__},
                },
            }
        if method == "tools/list":
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {"tools": self._tool_definitions()},
            }
        if method == "resources/list":
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {"resources": self._resource_definitions()},
            }
        if method == "resources/read":
            uri = str(params.get("uri", ""))
            if uri == "desktop://windows":
                data = self._handle_desktop_state({})["content"][0]["text"]
            elif uri == "desktop://audit/recent":
                data = json.dumps(
                    {
                        "chain_valid": self.security.audit_log.verify_chain(),
                        "entries": self.security.audit_log.recent(50),
                    },
                    indent=2,
                )
            elif uri == "desktop://config":
                data = json.dumps(self.cfg_mgr.current.to_dict(), indent=2)
            elif uri == "desktop://targets":
                data = json.dumps({"targets": self.targets.list_targets()}, indent=2)
            else:
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32602, "message": f"Unknown resource: {uri}"},
                }
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "contents": [
                        {"uri": uri, "mimeType": "application/json", "text": data}
                    ]
                },
            }
        if method == "tools/call":
            name = params.get("name")
            arguments = params.get("arguments") or {}
            dispatch = {
                "desktop_state": self._handle_desktop_state,
                "desktop_act": self._handle_desktop_act,
                "desktop_visual": self._handle_desktop_visual,
                "desktop_input": self._handle_desktop_input,
                "desktop_workflow": self._handle_desktop_workflow,
                "desktop_control": self._handle_desktop_control,
                "desktop_doctor": lambda a: self._text_result(
                    run_doctor(self.cfg_mgr.current, self._get_backend(a.get("target")))
                ),
                "browser_bridge": self._handle_browser_bridge,
                "terminal_exec": self._handle_terminal_exec,
            }
            handler = dispatch.get(name)
            if not handler:
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32601, "message": f"Unknown tool: {name}"},
                }
            cap_err = self._capability_error(str(name))
            if cap_err is not None:
                return {"jsonrpc": "2.0", "id": req_id, "result": cap_err}
            try:
                result = handler(arguments)
                return {"jsonrpc": "2.0", "id": req_id, "result": result}
            except Exception as exc:
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": self._text_result(
                        {"ok": False, "error": "INTERNAL_ERROR", "message": str(exc)},
                        is_error=True,
                    ),
                }

        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32601, "message": f"Method not found: {method}"},
        }

    def serve_stdio(self) -> None:
        try:
            for raw_line in sys.stdin:
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    req = json.loads(line)
                except json.JSONDecodeError as exc:
                    resp = {
                        "jsonrpc": "2.0",
                        "id": None,
                        "error": {"code": -32700, "message": str(exc)},
                    }
                    sys.stdout.write(json.dumps(resp) + "\n")
                    sys.stdout.flush()
                    continue
                resp = self.handle_jsonrpc(req)
                if resp is not None:
                    sys.stdout.write(json.dumps(resp) + "\n")
                    sys.stdout.flush()
        except BrokenPipeError:
            return

    def create_http_server(
        self, host: str | None = None, port: int | None = None
    ) -> ThreadingHTTPServer:
        cfg = self.cfg_mgr.current.backends
        expected_token = os.environ.get(cfg.http_bearer_token_env, "")
        mcp_server = self

        class Handler(BaseHTTPRequestHandler):
            def _send(self, code: int, payload: dict[str, Any]) -> None:
                raw = json.dumps(payload).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self) -> None:  # noqa: N802
                if self.path == "/health":
                    self._send(
                        200,
                        {
                            "ok": True,
                            "server": "noca-desktop-mcp",
                            "version": __version__,
                        },
                    )
                    return
                self._send(404, {"ok": False, "error": "NOT_FOUND"})

            def do_POST(self) -> None:  # noqa: N802
                if (
                    expected_token
                    and self.headers.get("Authorization") != f"Bearer {expected_token}"
                ):
                    self._send(401, {"ok": False, "error": "UNAUTHORIZED"})
                    return
                length = int(self.headers.get("Content-Length", "0"))
                if length > MAX_HTTP_BODY_BYTES:
                    self._send(
                        413,
                        {
                            "ok": False,
                            "error": "PAYLOAD_TOO_LARGE",
                            "max_bytes": MAX_HTTP_BODY_BYTES,
                        },
                    )
                    return
                body = self.rfile.read(length)
                try:
                    req = json.loads(body.decode("utf-8"))
                except Exception as exc:
                    self._send(
                        400,
                        {
                            "jsonrpc": "2.0",
                            "id": None,
                            "error": {"code": -32700, "message": str(exc)},
                        },
                    )
                    return
                resp = mcp_server.handle_jsonrpc(req)
                self._send(200, resp or {})

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

        class HighConcurrencyHTTPServer(ThreadingHTTPServer):
            request_queue_size = 128
            allow_reuse_address = True
            daemon_threads = True

        return HighConcurrencyHTTPServer(
            (host or cfg.http_host, port if port is not None else cfg.http_port),
            Handler,
        )

    def serve_http(self) -> None:
        httpd = self.create_http_server()
        httpd.serve_forever()
