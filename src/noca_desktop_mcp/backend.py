"""Pluggable DesktopBackend interface and NVIDIA NOCA Standalone Computer Controller (:8000) adapter.

Supports both the production NVIDIA NOCA computer-controller wire protocol
(`data.roots` / `data.state.outline` / `/screenshot/?root_id=` / `/actions` transactions)
and the simplified legacy mock schema used by offline tests (`data.windows` / `data.nodes`).
"""

from __future__ import annotations

import base64
import json
import os
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

from .config import BackendsConfig
from .transport import SHARED_HTTP_POOL


@dataclass
class WindowInfo:
    window_id: str
    title: str
    process_name: str
    pid: int | None = None
    monitor: int = 0
    focused: bool = False
    minimized: bool = False
    bounds: dict[str, int] = field(default_factory=dict)


@dataclass
class SnapshotResponse:
    state_id: str
    window_id: str
    nodes: list[dict[str, Any]]
    captured_at: float
    raw_meta: dict[str, Any] = field(default_factory=dict)


@dataclass
class ActionResponse:
    ok: bool
    status: str  # executed | refused | ttl_expired | focus_stolen | error
    successor_state_id: str | None = None
    error_code: str | None = None
    message: str = ""
    raw: dict[str, Any] = field(default_factory=dict)


class DesktopBackend(ABC):
    @abstractmethod
    def health(self) -> dict[str, Any]: ...

    @abstractmethod
    def list_windows(self) -> list[WindowInfo]: ...

    @abstractmethod
    def snapshot_semantic(self, window_id: str) -> SnapshotResponse: ...

    @abstractmethod
    def semantic_action(
        self,
        *,
        window_id: str,
        state_id: str,
        ref: str,
        action: str,
        text: str | None = None,
        idempotency_key: str | None = None,
    ) -> ActionResponse: ...

    @abstractmethod
    def screenshot(self, window_id: str | None = None) -> tuple[bytes, str]: ...

    @abstractmethod
    def pointer_action(
        self,
        *,
        state_id: str,
        action: str,
        x: int,
        y: int,
        button: str = "left",
        hover_first: bool = False,
        restore_cursor: bool = False,
        idempotency_key: str | None = None,
    ) -> ActionResponse: ...

    @abstractmethod
    def drag_sequence(
        self,
        *,
        state_id: str,
        points: list[tuple[int, int]],
        button: str = "left",
        restore_cursor: bool = False,
    ) -> ActionResponse: ...

    @abstractmethod
    def keyboard_action(
        self,
        *,
        state_id: str,
        text: str | None = None,
        keys: str | None = None,
        idempotency_key: str | None = None,
    ) -> ActionResponse: ...

    @abstractmethod
    def scroll_action(
        self,
        *,
        window_id: str,
        state_id: str,
        direction: str = "down",
        amount: int = 400,
    ) -> ActionResponse: ...


def _field_value(field_obj: Any) -> Any:
    """Unwrap NOCA semantic field wrappers ({status: present, value: ...}) or plain legacy scalars."""
    if isinstance(field_obj, dict):
        if field_obj.get("status") == "present":
            return field_obj.get("value")
        return None
    return field_obj


def _norm_title(title: str) -> str:
    return " ".join(title.lower().split())[:80]


class NocaStandaloneBackend(DesktopBackend):
    """Adapter for NVIDIA NOCA Computer Controller (HTTPS :8000) using Python stdlib only."""

    def __init__(self, cfg_getter: Any) -> None:
        self._cfg_getter = cfg_getter
        self._latest_state_ids: dict[str, tuple[str, float]] = {}
        self._semantic_state: dict[str, tuple[str, float]] = {}
        self._visual_state: dict[str, tuple[str, float]] = {}
        self._state_to_window: dict[str, str] = {}
        self._state_lane: dict[str, str] = {}
        self._visual_state_ids: set[str] = set()
        self._ref_actions: dict[str, list[str]] = {}
        self._root_map: dict[str, dict[str, Any]] = {}
        self._capture_geometry: dict[str, dict[str, Any]] = {}
        self._displays: list[dict[str, Any]] = []
        self._displays_ts = 0.0
        self._real_protocol: bool | None = None

    def _cfg(self) -> BackendsConfig:
        return self._cfg_getter().backends

    def _request(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
        expect_bytes: bool = False,
    ) -> Any:
        cfg = self._cfg()
        resp = SHARED_HTTP_POOL.request(
            base_url=cfg.noca_url,
            method=method,
            path=path,
            payload=payload,
            bearer_token=os.environ.get(cfg.noca_token_env, ""),
            timeout=float(cfg.request_timeout_sec),
            ca_cert=cfg.noca_ca_cert,
            allow_self_signed=cfg.allow_self_signed_loopback,
        )
        if resp.error is not None:
            if expect_bytes:
                return b"", {"error": resp.error}
            return {
                "ok": False,
                "error": {"code": "CONNECTION_ERROR", "message": resp.error},
            }
        if expect_bytes:
            return resp.body, resp.headers
        text = resp.body.decode("utf-8", errors="replace")
        try:
            return json.loads(text)
        except Exception:
            return {
                "ok": False,
                "error": {"code": f"HTTP_{resp.status}", "message": text},
            }

    # ------------------------------------------------------------------ health / artifacts
    def health(self) -> dict[str, Any]:
        res = self._request("GET", "/health/ready")
        if isinstance(res, dict) and res.get("ok"):
            return res
        live = self._request("GET", "/health/live")
        if isinstance(live, dict) and live.get("ok"):
            return live
        return self._request("GET", "/health")

    def get_artifact(self, artifact_id: str) -> bytes:
        res = self._request(
            "GET", f"/artifacts/{urllib.parse.quote(artifact_id)}", expect_bytes=True
        )
        return res[0] if isinstance(res, tuple) else b""

    # ------------------------------------------------------------------ display geometry / root pairing
    def _get_displays(self) -> list[dict[str, Any]]:
        now = time.time()
        if self._displays and now - self._displays_ts < 30.0:
            return self._displays
        res = self._request("GET", "/screenshot/screen")
        if isinstance(res, dict) and res.get("ok"):
            displays = (res.get("data") or {}).get("displays") or []
            parsed: list[dict[str, Any]] = []
            for d in displays:
                b = d.get("bounds_desktop_px") or {}
                if "width" in b:
                    parsed.append(
                        {
                            "x": float(b.get("x", 0)),
                            "y": float(b.get("y", 0)),
                            "width": float(b.get("width", 0)),
                            "height": float(b.get("height", 0)),
                            "primary": bool(d.get("primary", False)),
                        }
                    )
            parsed.sort(key=lambda d: (d["x"], d["y"]))
            if parsed:
                self._displays = parsed
                self._displays_ts = now
        return self._displays

    @staticmethod
    def _monitor_for(bounds: dict[str, int], displays: list[dict[str, Any]]) -> int:
        if not displays or not bounds:
            return 0
        cx = bounds.get("x", 0) + bounds.get("w", 0) / 2.0
        cy = bounds.get("y", 0) + bounds.get("h", 0) / 2.0
        best_idx, best_area = 0, -1.0
        for idx, d in enumerate(displays):
            ix1 = max(cx - 1, d["x"])
            ix2 = min(cx + 1, d["x"] + d["width"])
            iy1 = max(cy - 1, d["y"])
            iy2 = min(cy + 1, d["y"] + d["height"])
            inside = ix2 > ix1 and iy2 > iy1
            if inside:
                return idx
            area = max(
                0.0, min(cx + 1, d["x"] + d["width"]) - max(cx - 1, d["x"])
            ) * max(0.0, min(cy + 1, d["y"] + d["height"]) - max(cy - 1, d["y"]))
            if area > best_area:
                best_area, best_idx = area, idx
        return best_idx

    @staticmethod
    def _root_bounds(root: dict[str, Any]) -> dict[str, int] | None:
        b = root.get("bounds")
        if not isinstance(b, dict):
            return None
        if "width" in b or "height" in b:
            return {
                "x": int(round(float(b.get("x", 0)))),
                "y": int(round(float(b.get("y", 0)))),
                "w": int(round(float(b.get("width", 0)))),
                "h": int(round(float(b.get("height", 0)))),
            }
        return {
            "x": int(b.get("x", 0)),
            "y": int(b.get("y", 0)),
            "w": int(b.get("w", 0)),
            "h": int(b.get("h", 0)),
        }

    @staticmethod
    def _area(bounds: dict[str, int] | None) -> int:
        if not bounds:
            return 0
        return max(0, bounds.get("w", 0)) * max(0, bounds.get("h", 0))

    def _pick_root(
        self, candidates: list[dict[str, Any]], want_visual: bool
    ) -> dict[str, Any] | None:
        if not candidates:
            return None

        def score(r: dict[str, Any]) -> tuple:
            b = self._root_bounds(r)
            area = self._area(b)
            tiny = 1 if (area <= 16 or b is None) else 0
            focused = 0 if r.get("focused") else 1
            active = 0 if r.get("active") else 1
            return (tiny, focused, active, -area)

        latest_ts = max(
            (str(r.get("last_seen_at") or "") for r in candidates), default=""
        )
        return sorted(
            candidates,
            key=lambda r: (
                0 if str(r.get("last_seen_at") or "") == latest_ts else 1,
                *score(r),
            ),
        )[0]

    def _pair_roots(self, roots: list[dict[str, Any]]) -> list[WindowInfo]:
        import difflib

        displays = self._get_displays()
        by_pid: dict[int, str] = {}
        for r in roots:
            if r.get("app_name") and r.get("pid") is not None:
                try:
                    by_pid.setdefault(int(r["pid"]), str(r["app_name"]))
                except Exception:
                    pass

        groups: dict[tuple[Any, str], dict[str, Any]] = {}
        for r in roots:
            caps = set(r.get("capabilities") or [])
            prov = str(r.get("provider") or "")
            title = str(r.get("title") or "")
            pid = r.get("pid")
            is_sem = "semantic_observe" in caps or prov == "windows_uia"
            is_vis = "visual_observe" in caps or prov == "windows-win32"
            if not is_sem and not is_vis:
                continue
            key = (pid, _norm_title(title))
            g = groups.setdefault(key, {"semantic": [], "visual": []})
            if is_sem:
                g["semantic"].append(r)
            if is_vis:
                g["visual"].append(r)

        # Second pass: pair semantic-only and visual-only groups (Chrome's UIA pid differs from its win32 pid).
        sem_only = [
            (k, g) for k, g in groups.items() if g["semantic"] and not g["visual"]
        ]
        vis_only = [
            (k, g) for k, g in groups.items() if g["visual"] and not g["semantic"]
        ]
        used_vis: set[tuple[Any, str]] = set()
        # 2a: exact normalized title match across PIDs
        for sk, sg in sem_only:
            stitle = _norm_title(str(sg["semantic"][0].get("title") or ""))
            if not stitle:
                continue
            for vk, vg in vis_only:
                if vk in used_vis:
                    continue
                vtitle = _norm_title(str(vg["visual"][0].get("title") or ""))
                if vtitle and vtitle == stitle:
                    groups[vk]["semantic"].extend(sg["semantic"])
                    sg["semantic"] = []
                    used_vis.add(vk)
                    break
        # 2b: title similarity (same PID >= 0.55, cross-PID >= 0.85)
        for sk, sg in sem_only:
            if not sg["semantic"]:
                continue
            stitle = _norm_title(str(sg["semantic"][0].get("title") or ""))
            if not stitle:
                continue
            best_key, best_ratio, best_same_pid = None, 0.0, False
            for vk, vg in vis_only:
                if vk in used_vis:
                    continue
                vtitle = _norm_title(str(vg["visual"][0].get("title") or ""))
                if not vtitle:
                    continue
                ratio = difflib.SequenceMatcher(None, stitle, vtitle).ratio()
                same_pid = vk[0] == sk[0]
                if same_pid and ratio >= 0.55 and ratio > best_ratio:
                    best_key, best_ratio, best_same_pid = vk, ratio, True
                elif (
                    not same_pid
                    and not best_same_pid
                    and ratio >= 0.85
                    and ratio > best_ratio
                ):
                    best_key, best_ratio = vk, ratio
            if best_key is not None:
                groups[best_key]["semantic"].extend(sg["semantic"])
                sg["semantic"] = []
                used_vis.add(best_key)

        window_map: dict[str, dict[str, Any]] = {}
        out: list[WindowInfo] = []
        seen_window_keys: set[tuple[str, str]] = set()
        for (pid, _nt), g in groups.items():
            vis = self._pick_root(g["visual"], want_visual=True)
            sem = self._pick_root(g["semantic"], want_visual=False)
            if vis is None and sem is None:
                continue
            vb = self._root_bounds(vis) if vis else None
            sb = self._root_bounds(sem) if sem else None
            # Skip 1x1 helper/ghost windows that have no semantic surface
            if sem is None and self._area(vb) <= 16:
                continue
            title = str((vis or {}).get("title") or (sem or {}).get("title") or "")
            if not title and sem is None:
                continue
            if vis is not None and vb and self._area(vb) > 0:
                bounds = vb
            elif sb and self._area(sb) > 0:
                bounds = sb
            else:
                bounds = vb or sb or {"x": 0, "y": 0, "w": 0, "h": 0}
            canonical = str(
                (vis or {}).get("root_id") or (sem or {}).get("root_id") or ""
            )
            if not canonical:
                continue
            process_name = str(
                (vis or {}).get("app_name") or (sem or {}).get("app_name") or ""
            )
            if not process_name and pid is not None:
                try:
                    process_name = by_pid.get(int(pid), "")
                except Exception:
                    process_name = ""
            dedupe_key = (_norm_title(title), process_name.lower())
            if title and dedupe_key in seen_window_keys:
                continue
            if title:
                seen_window_keys.add(dedupe_key)
            focused = bool((vis or {}).get("focused") or (sem or {}).get("focused"))
            area = self._area(bounds)
            minimized = area <= 16 or bounds.get("x", 0) < -30000
            window_map[canonical] = {
                "semantic_root_id": str((sem or {}).get("root_id") or ""),
                "visual_root_id": str((vis or {}).get("root_id") or ""),
                "origin": (float(bounds.get("x", 0)), float(bounds.get("y", 0))),
                "bounds": bounds,
                "title": title,
                "pid": pid,
                "process_name": process_name,
            }
            out.append(
                WindowInfo(
                    window_id=canonical,
                    title=title,
                    process_name=process_name,
                    pid=pid,
                    monitor=self._monitor_for(bounds, displays),
                    focused=focused,
                    minimized=minimized,
                    bounds=bounds,
                )
            )
        self._root_map = window_map
        out.sort(
            key=lambda w: (
                0 if w.focused else 1,
                w.monitor,
                w.pid or 0,
                w.title.lower(),
            )
        )
        return out

    def list_windows(self) -> list[WindowInfo]:
        res = self._request("GET", "/accessibility/windows")
        if not isinstance(res, dict) or not res.get("ok"):
            return []
        data = res.get("data") or {}
        roots = data.get("roots")
        if isinstance(roots, list):
            self._real_protocol = True
            # Default page size is 100 roots; raise the limit when the controller reports truncation.
            if data.get("truncated"):
                res_full = self._request("GET", "/accessibility/windows?limit=500")
                if (
                    isinstance(res_full, dict)
                    and res_full.get("ok")
                    and isinstance((res_full.get("data") or {}).get("roots"), list)
                ):
                    roots = res_full["data"]["roots"]
            return self._pair_roots(roots)
        items = data.get("windows")
        if isinstance(items, list):
            if self._real_protocol is None:
                self._real_protocol = False
            self._root_map = {}
            return [
                WindowInfo(
                    window_id=str(w.get("window_id") or w.get("id") or ""),
                    title=str(w.get("title") or w.get("name") or ""),
                    process_name=str(w.get("process_name") or w.get("app") or ""),
                    pid=w.get("pid"),
                    monitor=int(w.get("monitor", 0)),
                    focused=bool(w.get("focused", False)),
                    minimized=bool(w.get("minimized", False)),
                    bounds=w.get("bounds") or {},
                )
                for w in items
            ]
        return []

    def _resolve_roots(self, window_id: str) -> dict[str, Any]:
        entry = self._root_map.get(window_id)
        if entry is None and self._real_protocol:
            self.list_windows()
            entry = self._root_map.get(window_id)
            if entry is None:
                for e in self._root_map.values():
                    if (
                        e.get("semantic_root_id") == window_id
                        or e.get("visual_root_id") == window_id
                    ):
                        return e
        if entry is None and self._real_protocol and str(window_id).startswith("root_"):
            return {
                "semantic_root_id": window_id,
                "visual_root_id": window_id,
                "origin": (0.0, 0.0),
                "bounds": {},
            }
        return entry or {
            "semantic_root_id": "",
            "visual_root_id": "",
            "origin": (0.0, 0.0),
            "bounds": {},
        }

    # ------------------------------------------------------------------ state caches
    def get_cached_state_id(self, window_id: str, lane: str = "semantic") -> str | None:
        if lane == "visual":
            entry = self._visual_state.get(window_id)
            return entry[0] if entry else None
        entry = self._semantic_state.get(window_id) or self._latest_state_ids.get(
            window_id
        )
        return entry[0] if entry else None

    def _cache_state(self, window_id: str, state_id: str, lane: str) -> None:
        now = time.time()
        self._state_to_window[state_id] = window_id
        self._state_lane[state_id] = lane
        if lane == "visual":
            self._visual_state[window_id] = (state_id, now)
            self._visual_state_ids.add(state_id)
        else:
            self._semantic_state[window_id] = (state_id, now)
            self._latest_state_ids[window_id] = (state_id, now)

    def ensure_visual_state(self, window_id: str, max_age_ms: int = 1500) -> str:
        """Return a fresh-enough visual-lane state_id for pointer/keyboard/scroll actions on window_id."""
        entry = self._visual_state.get(window_id)
        if entry and (time.time() - entry[1]) * 1000.0 <= max_age_ms:
            return entry[0]
        if self._real_protocol:
            _raw, sid = self.screenshot(window_id)
            if sid:
                return sid
        cached = self.get_cached_state_id(
            window_id, lane="visual"
        ) or self.get_cached_state_id(window_id, lane="semantic")
        if cached:
            return cached
        return self.snapshot_semantic(window_id).state_id

    def _visual_sid_for(self, state_id: str) -> str:
        if not self._real_protocol:
            return state_id
        if state_id and self._state_lane.get(state_id) == "visual":
            return state_id
        wid = self._state_to_window.get(state_id)
        if wid:
            sid = self.ensure_visual_state(wid, max_age_ms=0)
            if sid:
                return sid
        return state_id

    # ------------------------------------------------------------------ semantic observation
    def _normalize_node(
        self, node: dict[str, Any], origin_x: float, origin_y: float
    ) -> dict[str, Any] | None:
        if node.get("visible") is False:
            return None
        raw_name = node.get("name")
        name = _field_value(raw_name)
        name = "" if name is None else str(name)
        raw_val = node.get("value")
        val = _field_value(raw_val)
        val_redacted = isinstance(raw_val, dict) and raw_val.get("status") == "redacted"
        actions = [str(a) for a in (node.get("actions") or [])]
        ref = str(node.get("ref") or "")
        if ref:
            self._ref_actions[ref] = actions
        bounds = node.get("bounds")
        nb: dict[str, int] | None = None
        if isinstance(bounds, dict):
            if "width" in bounds or "height" in bounds:
                nb = {
                    "x": int(round(float(bounds.get("x", 0)) - origin_x)),
                    "y": int(round(float(bounds.get("y", 0)) - origin_y)),
                    "w": int(round(float(bounds.get("width", 0)))),
                    "h": int(round(float(bounds.get("height", 0)))),
                }
            else:
                nb = {
                    "x": int(bounds.get("x", 0)),
                    "y": int(bounds.get("y", 0)),
                    "w": int(bounds.get("w", 0)),
                    "h": int(bounds.get("h", 0)),
                }
        return {
            "depth": int(node.get("depth", 0)),
            "role": str(node.get("role", "unknown")),
            "name": name,
            "value": None if val is None else str(val),
            "ref": ref,
            "actions": actions,
            "protected": bool(node.get("protected")) or val_redacted,
            "bounds": nb,
            "focused": bool(node.get("focused", False)),
            "enabled": node.get("enabled"),
            "visible": node.get("visible"),
        }

    def snapshot_semantic(self, window_id: str) -> SnapshotResponse:
        entry = self._resolve_roots(window_id)
        sem_root = entry.get("semantic_root_id") or window_id
        origin_x, origin_y = entry.get("origin", (0.0, 0.0))
        res = self._request(
            "POST",
            "/accessibility/snapshot",
            {
                "scope": {"type": "root", "root_id": sem_root},
                "view": "actionable",
                "retain": True,
                "max_nodes": 1000,
                "max_depth": 25,
            },
        )
        if not isinstance(res, dict):
            res = {}
        data = res.get("data") or {}
        state = data.get("state") or {}
        state_id = str(
            (state.get("header") or {}).get("state_id") or data.get("state_id") or ""
        )
        outline = state.get("outline")
        nodes: list[dict[str, Any]] = []
        if isinstance(outline, list):
            self._real_protocol = True
            for raw_node in outline:
                if isinstance(raw_node, dict):
                    norm = self._normalize_node(raw_node, origin_x, origin_y)
                    if norm is not None:
                        nodes.append(norm)
        else:
            nodes = data.get("nodes") or state.get("nodes") or []
            if self._real_protocol is None:
                self._real_protocol = False
        now = time.time()
        if state_id:
            self._cache_state(window_id, state_id, "semantic")
        return SnapshotResponse(
            state_id=state_id,
            window_id=window_id,
            nodes=nodes,
            captured_at=now,
            raw_meta=res,
        )

    # ------------------------------------------------------------------ response classification
    def _classify_response(
        self, res: dict[str, Any], window_id: str | None = None, lane: str = "semantic"
    ) -> ActionResponse:
        if not isinstance(res, dict):
            return ActionResponse(
                False, "error", error_code="INVALID_RESPONSE", message=str(res)
            )
        ok = bool(res.get("ok", False))
        err = res.get("error") or {}
        data = res.get("data") or {}
        succ = data.get("final_successor_state_id") or res.get(
            "final_successor_state_id"
        )
        if succ and window_id:
            self._cache_state(window_id, str(succ), lane)
        if not isinstance(err, dict):
            err = {"message": str(err)}

        if ok:
            results = data.get("results")
            if isinstance(results, list) and results:
                r0 = results[0] or {}
                ex = r0.get("execution") or {}
                st = str(ex.get("status") or "dispatched").lower()
                cleanup = r0.get("cleanup") or {}
                cleanup_status = str(cleanup.get("status") or "")
                message = ""
                if cleanup_status and cleanup_status not in {"not_needed", "completed"}:
                    message = f"cleanup={cleanup_status}"
                if st in {"dispatched", "executed", "succeeded", "ok"}:
                    return ActionResponse(
                        True,
                        "executed",
                        successor_state_id=succ,
                        message=message,
                        raw=res,
                    )
                err_code = str(ex.get("native_error_category") or st).upper()
                if st in {"refused", "not_run", "not_dispatched"}:
                    return ActionResponse(
                        False,
                        "refused",
                        error_code=err_code,
                        message=message or st,
                        raw=res,
                    )
                return ActionResponse(
                    False, "error", error_code=err_code, message=message or st, raw=res
                )
            if res.get("execution", {}).get("status", "executed") != "refused":
                return ActionResponse(
                    True, "executed", successor_state_id=succ, message="", raw=res
                )

        err_code = str(
            err.get("code") or (res.get("execution") or {}).get("status") or ""
        )
        msg = str(err.get("message") or res.get("message") or "")
        code_upper = err_code.upper()
        if "TTL" in code_upper or "EXPIRED" in code_upper:
            return ActionResponse(
                False, "ttl_expired", error_code=err_code, message=msg, raw=res
            )
        if "FOCUS" in code_upper or "OCCLUD" in code_upper or "STALE" in code_upper:
            return ActionResponse(
                False, "focus_stolen", error_code=err_code, message=msg, raw=res
            )
        if "REFUSED" in code_upper or "POLICY" in code_upper:
            return ActionResponse(
                False, "refused", error_code=err_code, message=msg, raw=res
            )
        return ActionResponse(
            False, "error", error_code=err_code or "UNKNOWN_ERROR", message=msg, raw=res
        )

    # ------------------------------------------------------------------ semantic actions
    def _map_semantic_action(
        self, ref: str, action: str, text: str | None
    ) -> tuple[str, dict[str, Any]]:
        advertised = self._ref_actions.get(ref, [])
        act = action
        extra: dict[str, Any] = {}
        if advertised:
            # On the real Windows UIA provider `press` is advertised but rejected with 422
            # unsupported_capability; `invoke` is the supported pattern for buttons.
            if act == "press" and "invoke" in advertised:
                act = "invoke"
            elif (
                act == "set_text"
                and "set_text" not in advertised
                and "set_value" in advertised
            ):
                act = "set_value"
        if act == "set_text" and text is not None:
            extra["text"] = text
        elif act == "set_value" and text is not None:
            extra["value"] = text
        return act, extra

    def semantic_action(
        self,
        *,
        window_id: str,
        state_id: str,
        ref: str,
        action: str,
        text: str | None = None,
        idempotency_key: str | None = None,
    ) -> ActionResponse:
        key = idempotency_key or str(uuid.uuid4())
        if self._real_protocol:
            act_name, extra = self._map_semantic_action(ref, action, text)
            act_obj: dict[str, Any] = {
                "action": act_name,
                "target": {"ref": ref},
                **extra,
            }
            payload = {
                "state_id": state_id,
                "idempotency_key": key,
                "deadline_ms": 30000,
                "actions": [act_obj],
            }
            res = self._request("POST", "/actions", payload)
            # 422 unsupported_capability is rejected before admission (nothing dispatched):
            # safely fall back to the provider's equivalent native pattern once.
            err = res.get("error") if isinstance(res, dict) else None
            if (
                isinstance(res, dict)
                and not res.get("ok")
                and isinstance(err, dict)
                and str(err.get("code", "")).lower() == "unsupported_capability"
            ):
                fallback: tuple[str, dict[str, Any]] | None = None
                if act_name == "press":
                    fallback = ("invoke", {})
                elif act_name == "set_text":
                    fallback = (
                        "set_value",
                        {"value": text} if text is not None else {},
                    )
                elif act_name == "invoke":
                    fallback = ("press", {})
                if fallback:
                    fb_name, fb_extra = fallback
                    res = self._request(
                        "POST",
                        "/actions",
                        {
                            "state_id": state_id,
                            "idempotency_key": str(uuid.uuid4()),
                            "deadline_ms": 30000,
                            "actions": [
                                {"action": fb_name, "target": {"ref": ref}, **fb_extra}
                            ],
                        },
                    )
            return self._classify_response(res, window_id=window_id, lane="semantic")

        act_obj = {"type": action, "target": {"ref": ref}}
        if text is not None:
            act_obj["text"] = text
        payload = {
            "lane": "semantic",
            "state_id": state_id,
            "idempotency_key": key,
            "actions": [act_obj],
        }
        res = self._request("POST", "/actions", payload)
        return self._classify_response(res, window_id=window_id, lane="semantic")

    def semantic_action_batch(
        self,
        *,
        window_id: str,
        state_id: str,
        actions: list[dict[str, Any]],
        idempotency_key: str | None = None,
    ) -> ActionResponse:
        """Dispatch up to 20 ordered semantic actions in one atomic NOCA /actions transaction."""
        key = idempotency_key or str(uuid.uuid4())
        compiled: list[dict[str, Any]] = []
        for item in actions[:20]:
            ref = str(item["ref"])
            act = str(item["action"])
            txt = item.get("text")
            if self._real_protocol:
                act_name, extra = self._map_semantic_action(ref, act, txt)
                compiled.append({"action": act_name, "target": {"ref": ref}, **extra})
            else:
                obj: dict[str, Any] = {"type": act, "target": {"ref": ref}}
                if txt is not None:
                    obj["text"] = txt
                compiled.append(obj)
        payload: dict[str, Any] = {
            "state_id": state_id,
            "idempotency_key": key,
            "actions": compiled,
        }
        if self._real_protocol:
            payload["deadline_ms"] = 30000
        else:
            payload["lane"] = "semantic"
        res = self._request("POST", "/actions", payload)
        return self._classify_response(res, window_id=window_id, lane="semantic")

    # ------------------------------------------------------------------ screenshots
    def _parse_screenshot_response(
        self, raw: bytes, headers: dict[str, Any], window_id: str | None
    ) -> tuple[bytes, str]:
        if not raw:
            return b"", ""
        ct = str(headers.get("content-type") or "").lower()
        if ct.startswith("application/json") or raw[:1] in (b"{", b"["):
            try:
                env = json.loads(raw.decode("utf-8"))
            except Exception:
                env = None
            if isinstance(env, dict):
                if env.get("ok"):
                    state = (env.get("data") or {}).get("state") or {}
                    sid = str((state.get("header") or {}).get("state_id") or "")
                    img = state.get("image") or {}
                    disp = img.get("disposition")
                    data_bytes = b""
                    if disp == "inline":
                        data_bytes = base64.b64decode(img.get("base64") or "")
                    elif disp == "artifact":
                        data_bytes = self.get_artifact(
                            str(img.get("artifact_id") or "")
                        )
                    if sid and window_id:
                        self._cache_state(window_id, sid, "visual")
                    if window_id:
                        self._capture_geometry[window_id] = state.get("geometry") or {}
                    return data_bytes, sid
                return b"", ""
        sid = str(headers.get("x-state-id") or "")
        if window_id and sid:
            self._cache_state(window_id, sid, "visual")
        return raw, sid

    def screenshot(self, window_id: str | None = None) -> tuple[bytes, str]:
        entry: dict[str, Any] = {}
        if self._real_protocol:
            entry = self._resolve_roots(window_id) if window_id else {}
            root_id = str(
                entry.get("visual_root_id")
                or (
                    window_id
                    if window_id and str(window_id).startswith("root_")
                    else ""
                )
                or ""
            )
            path = (
                f"/screenshot/?root_id={urllib.parse.quote(root_id)}&media_type=image/png"
                if root_id
                else "/screenshot/"
            )
        else:
            path = f"/screenshot?window_id={window_id}" if window_id else "/screenshot"
        raw, headers = self._request("GET", path, expect_bytes=True)
        data_bytes, sid = self._parse_screenshot_response(raw, headers, window_id)
        if data_bytes:
            return data_bytes, sid

        # Fallback for secondary/negative-origin monitor HTTP 500 on root_id capture:
        # fall back to display-level capture when real NOCA returns empty bytes.
        if self._real_protocol and window_id:
            fb_raw, fb_headers = self._request(
                "GET", "/screenshot/?media_type=image/png", expect_bytes=True
            )
            fb_bytes, fb_sid = self._parse_screenshot_response(
                fb_raw, fb_headers, window_id
            )
            if fb_bytes:
                return fb_bytes, fb_sid
        return b"", ""

    # ------------------------------------------------------------------ pointer / drag / keyboard / scroll
    def pointer_action(
        self,
        *,
        state_id: str,
        action: str,
        x: int,
        y: int,
        button: str = "left",
        hover_first: bool = False,
        restore_cursor: bool = False,
        idempotency_key: str | None = None,
    ) -> ActionResponse:
        key = idempotency_key or str(uuid.uuid4())
        if self._real_protocol:
            sid = self._visual_sid_for(state_id)
            point_target = {"point": {"space": "capture_px", "x": int(x), "y": int(y)}}
            if hover_first and action in {"click", "double_click"}:
                self._request(
                    "POST",
                    "/mouse/moveTo",
                    {
                        "state_id": sid,
                        "idempotency_key": str(uuid.uuid4()),
                        "target": point_target,
                    },
                )
            payload = {
                "state_id": sid,
                "idempotency_key": key,
                "button": button,
                "count": 2 if action == "double_click" else 1,
                "target": point_target,
            }
            res = self._request("POST", "/mouse/click", payload)
            return self._classify_response(res, lane="visual")

        if hover_first and action == "click":
            self._request(
                "POST",
                "/mouse/move",
                {
                    "state_id": state_id,
                    "target": {"point": {"space": "capture_px", "x": x, "y": y}},
                },
            )
        payload = {
            "state_id": state_id,
            "idempotency_key": key,
            "button": button,
            "restore_cursor": restore_cursor,
            "target": {"point": {"space": "capture_px", "x": x, "y": y}},
        }
        route = (
            "/mouse/click"
            if action in {"click", "double_click"}
            else f"/mouse/{action}"
        )
        res = self._request("POST", route, payload)
        return self._classify_response(res, lane="visual")

    def drag_sequence(
        self,
        *,
        state_id: str,
        points: list[tuple[int, int]],
        button: str = "left",
        restore_cursor: bool = False,
    ) -> ActionResponse:
        """Execute a pointer drag. Real NOCA uses /mouse/drag; legacy mock uses down -> move -> up."""
        if len(points) < 2:
            return ActionResponse(
                False,
                "error",
                error_code="INVALID_DRAG",
                message="Drag requires >= 2 points.",
            )
        if self._real_protocol:
            sid = self._visual_sid_for(state_id)
            x0, y0 = points[0]
            x1, y1 = points[-1]
            payload = {
                "state_id": sid,
                "idempotency_key": str(uuid.uuid4()),
                "from": {"point": {"space": "capture_px", "x": int(x0), "y": int(y0)}},
                "to": {"point": {"space": "capture_px", "x": int(x1), "y": int(y1)}},
                "button": button,
                "steps": max(2, min(len(points), 200)),
                "duration_ms": 200,
            }
            res = self._request("POST", "/mouse/drag", payload)
            return self._classify_response(res, lane="visual")

        x0, y0 = points[0]
        down_res = self._classify_response(
            self._request(
                "POST",
                "/mouse/down",
                {
                    "state_id": state_id,
                    "button": button,
                    "target": {"point": {"space": "capture_px", "x": x0, "y": y0}},
                },
            ),
            lane="visual",
        )
        if not down_res.ok:
            return down_res
        last_x, last_y = x0, y0
        try:
            for px, py in points[1:]:
                last_x, last_y = px, py
                mv = self._classify_response(
                    self._request(
                        "POST",
                        "/mouse/move",
                        {
                            "state_id": state_id,
                            "target": {
                                "point": {"space": "capture_px", "x": px, "y": py}
                            },
                        },
                    ),
                    lane="visual",
                )
                if not mv.ok:
                    return mv
            return ActionResponse(
                True, "executed", message=f"Dragged across {len(points)} points."
            )
        finally:
            # Always release mouse button so a mid-drag failure never leaves button stuck down
            self._request(
                "POST",
                "/mouse/up",
                {
                    "state_id": state_id,
                    "button": button,
                    "restore_cursor": restore_cursor,
                    "target": {
                        "point": {"space": "capture_px", "x": last_x, "y": last_y}
                    },
                },
            )

    def keyboard_action(
        self,
        *,
        state_id: str,
        text: str | None = None,
        keys: str | None = None,
        idempotency_key: str | None = None,
    ) -> ActionResponse:
        key = idempotency_key or str(uuid.uuid4())
        if self._real_protocol:
            sid = self._visual_sid_for(state_id)
            focused = {"focused": True}
            if text is not None:
                exec_cfg = getattr(self._cfg_getter(), "execution", None)
                safe_fallback = bool(
                    getattr(exec_cfg, "windows_safe_type_fallback", True)
                )
                interval_ms = int(getattr(exec_cfg, "type_interval_ms", 15))
                payload_type: dict[str, Any] = {
                    "state_id": sid,
                    "idempotency_key": key,
                    "target": focused,
                    "text": text,
                }
                # Mitigates upstream NVIDIA NOCA v0.0.1 issue #79 (interval_ms=0 drops chars after space).
                if safe_fallback:
                    payload_type["interval_ms"] = max(15, interval_ms)
                res = self._request("POST", "/keyboard/type", payload_type)
                return self._classify_response(res, lane="visual")
            key_str = keys or ""
            if "+" in key_str and len(key_str) > 1:
                parts = [p.strip() for p in key_str.split("+") if p.strip()]
                res = self._request(
                    "POST",
                    "/keyboard/hotkey",
                    {
                        "state_id": sid,
                        "idempotency_key": key,
                        "target": focused,
                        "keys": parts,
                    },
                )
            else:
                res = self._request(
                    "POST",
                    "/keyboard/keyPress",
                    {
                        "state_id": sid,
                        "idempotency_key": key,
                        "target": focused,
                        "key": key_str,
                    },
                )
            return self._classify_response(res, lane="visual")

        payload: dict[str, Any] = {"state_id": state_id, "idempotency_key": key}
        if text is not None:
            payload["text"] = text
            route = "/keyboard/type"
        else:
            payload["keys"] = keys or ""
            route = "/keyboard/press"
        res = self._request("POST", route, payload)
        return self._classify_response(res, lane="visual")

    def scroll_action(
        self,
        *,
        window_id: str,
        state_id: str,
        direction: str = "down",
        amount: int = 400,
    ) -> ActionResponse:
        if self._real_protocol:
            raw, visual_sid = self.screenshot(window_id)
            cx, cy = 200, 200
            if raw:
                try:
                    import io

                    from PIL import Image

                    with Image.open(io.BytesIO(raw)) as im:
                        cx, cy = im.size[0] // 2, im.size[1] // 2
                except Exception:
                    bounds = (self._root_map.get(window_id) or {}).get("bounds") or {}
                    cx = int(bounds.get("w", 400) // 2)
                    cy = int(bounds.get("h", 400) // 2)
            payload = {
                "state_id": visual_sid or state_id,
                "idempotency_key": str(uuid.uuid4()),
                "target": {
                    "point": {"space": "capture_px", "x": int(cx), "y": int(cy)}
                },
                "direction": direction
                if direction in {"up", "down", "left", "right"}
                else "down",
                "amount": max(1, min(int(amount), 10000)),
            }
            res = self._request("POST", "/mouse/scroll", payload)
            return self._classify_response(res, window_id=window_id, lane="visual")

        payload = {
            "state_id": state_id,
            "window_id": window_id,
            "direction": direction,
            "amount": amount,
        }
        res = self._request("POST", "/mouse/scroll", payload)
        return self._classify_response(res, window_id=window_id, lane="visual")
