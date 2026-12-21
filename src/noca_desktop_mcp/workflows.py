"""High-level zero-round-trip workflows:
- desktop_scroll_until (virtualized list local loop)
- wait_for_stable (async spinner / debounce settling)
- wait_for_human_handoff (2FA / CAPTCHA / UAC auto-resume)
- Bezier drag generator & native file dialog path validator
- RecipeManager with self-healing fuzzy semantic matching (0-token replay + seamless AI fallback)
"""

from __future__ import annotations

import json
import math
import os
import re
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable

from .backend import DesktopBackend
from .config import AppConfig
from .matcher import find_best_control
from .perception import SemanticPerceptionEngine


@dataclass
class RecipeStep:
    action: str
    target_name: str
    target_role: str
    text_template: str | None = None


@dataclass
class WorkflowRecipe:
    name: str
    window_process: str
    steps: list[RecipeStep] = field(default_factory=list)
    created_at: float = field(default_factory=time.time)


class RecipeManager:
    """Record-once, replay-at-0-LLM-tokens hybrid RPA + self-healing AI engine."""

    def __init__(self, storage_dir: str | Path | None = None) -> None:
        self._dir = Path(storage_dir) if storage_dir else Path.home() / ".config" / "noca-desktop-mcp" / "recipes"
        self._recording_name: str | None = None
        self._recording_process: str = ""
        self._recorded_steps: list[RecipeStep] = []

    def start_recording(self, name: str, window_process: str) -> None:
        self._recording_name = name
        self._recording_process = window_process
        self._recorded_steps = []

    def record_step(self, *, action: str, target_name: str, target_role: str, text: str | None = None) -> None:
        if self._recording_name is None:
            return
        self._recorded_steps.append(
            RecipeStep(action=action, target_name=target_name, target_role=target_role, text_template=text)
        )

    def stop_and_save(self) -> WorkflowRecipe | None:
        if self._recording_name is None:
            return None
        recipe = WorkflowRecipe(
            name=self._recording_name,
            window_process=self._recording_process,
            steps=list(self._recorded_steps),
        )
        self._dir.mkdir(parents=True, exist_ok=True)
        path = self._dir / f"{recipe.name}.json"
        path.write_text(json.dumps(asdict(recipe), indent=2), encoding="utf-8")
        self._recording_name = None
        self._recorded_steps = []
        return recipe

    def load(self, name: str) -> WorkflowRecipe | None:
        path = self._dir / f"{name}.json"
        if not path.exists():
            return None
        raw = json.loads(path.read_text(encoding="utf-8"))
        return WorkflowRecipe(
            name=raw["name"],
            window_process=raw.get("window_process", ""),
            steps=[RecipeStep(**s) for s in raw.get("steps", [])],
            created_at=raw.get("created_at", 0.0),
        )

    def replay(
        self,
        *,
        name: str,
        window_id: str,
        params: dict[str, str],
        backend: DesktopBackend,
        perception: SemanticPerceptionEngine,
        cfg: AppConfig,
    ) -> dict[str, Any]:
        recipe = self.load(name)
        if not recipe:
            return {"ok": False, "error": f"Recipe '{name}' not found."}

        completed = 0
        healed_steps: list[dict[str, Any]] = []
        for idx, step in enumerate(recipe.steps):
            snap = backend.snapshot_semantic(window_id)
            compiled = perception.compile_tree(
                window_id=window_id,
                nodes=snap.nodes,
                p_cfg=cfg.perception,
                s_cfg=cfg.security,
                force_full=True,
            )
            matches = find_best_control(
                box_map=compiled.box_map,
                target_name=step.target_name,
                target_role=step.target_role,
                required_action=step.action,
                min_score=0.65,
            )
            if not matches:
                return {
                    "ok": False,
                    "status": "HANDOFF_TO_LLM",
                    "failed_step_index": idx,
                    "completed_steps": completed,
                    "reason": f"Element {step.target_role} '{step.target_name}' not found; handing off to LLM with fresh UI tree.",
                    "current_ui": compiled.compact_text,
                    "state_id": snap.state_id,
                }
            best = matches[0]
            if best.reason != "exact_normalized":
                healed_steps.append({"step": idx, "wanted": step.target_name, "matched": best.name, "score": best.score, "reason": best.reason})

            text_val = step.text_template
            if text_val is not None:
                for pk, pv in params.items():
                    text_val = text_val.replace(f"{{{pk}}}", str(pv))
            res = backend.semantic_action(
                window_id=window_id,
                state_id=snap.state_id,
                ref=best.ref,
                action=step.action,
                text=text_val,
            )
            if not res.ok:
                return {
                    "ok": False,
                    "status": "HANDOFF_TO_LLM",
                    "failed_step_index": idx,
                    "completed_steps": completed,
                    "reason": f"Action failed ({res.status}): {res.message}",
                }
            completed += 1

        return {
            "ok": True,
            "status": "REPLAY_COMPLETED",
            "completed_steps": completed,
            "self_healed_steps": healed_steps,
            "llm_tokens_used": 0,
        }


def scroll_until_match(
    *,
    window_id: str,
    pattern: str,
    direction: str,
    max_scrolls: int,
    backend: DesktopBackend,
    perception: SemanticPerceptionEngine,
    cfg: AppConfig,
) -> dict[str, Any]:
    regex = re.compile(pattern, re.IGNORECASE)
    prev_hash = None
    stagnant = 0

    for attempt in range(max_scrolls + 1):
        snap = backend.snapshot_semantic(window_id)
        compiled = perception.compile_tree(
            window_id=window_id, nodes=snap.nodes, p_cfg=cfg.perception, s_cfg=cfg.security, force_full=True
        )
        matches = [entry for entry in compiled.box_map.values() if regex.search(entry["name"])]
        if matches:
            return {"ok": True, "found": True, "scrolls_performed": attempt, "state_id": snap.state_id, "matches": matches}
        if compiled.tree_hash == prev_hash:
            stagnant += 1
            if stagnant >= 2:
                return {"ok": True, "found": False, "scrolls_performed": attempt, "reason": "END_OF_SCROLLABLE_LIST", "state_id": snap.state_id}
        else:
            stagnant = 0
        prev_hash = compiled.tree_hash

        if attempt < max_scrolls:
            sres = backend.scroll_action(window_id=window_id, state_id=snap.state_id, direction=direction)
            if not sres.ok:
                return {"ok": False, "found": False, "scrolls_performed": attempt, "reason": sres.message}

    return {"ok": True, "found": False, "scrolls_performed": max_scrolls, "reason": "MAX_SCROLLS_REACHED"}


def wait_for_ui_stable(
    *,
    window_id: str,
    settle_ms: int,
    timeout_ms: int,
    backend: DesktopBackend,
    perception: SemanticPerceptionEngine,
    cfg: AppConfig,
    poll_fn: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    start = time.time()
    last_hash = None
    stable_since = start
    latest_snap = None
    latest_compiled = None

    while (time.time() - start) * 1000.0 <= timeout_ms:
        latest_snap = backend.snapshot_semantic(window_id)
        latest_compiled = perception.compile_tree(
            window_id=window_id, nodes=latest_snap.nodes, p_cfg=cfg.perception, s_cfg=cfg.security, force_full=True
        )
        now = time.time()
        if latest_compiled.tree_hash == last_hash:
            if (now - stable_since) * 1000.0 >= settle_ms:
                return {"ok": True, "settled": True, "elapsed_ms": int((now - start) * 1000), "state_id": latest_snap.state_id, "tree_hash": latest_compiled.tree_hash}
        else:
            last_hash = latest_compiled.tree_hash
            stable_since = now
        poll_fn(0.05)

    return {"ok": True, "settled": False, "elapsed_ms": timeout_ms, "state_id": latest_snap.state_id if latest_snap else None}


def wait_for_human_handoff(
    *,
    window_id: str,
    reason: str,
    resume_pattern: str,
    timeout_ms: int,
    backend: DesktopBackend,
    perception: SemanticPerceptionEngine,
    cfg: AppConfig,
    poll_fn: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Pause cleanly for 2FA/CAPTCHA/UAC and auto-resume once resume_pattern appears in window title or UI tree."""
    regex = re.compile(resume_pattern, re.IGNORECASE)
    start = time.time()
    while (time.time() - start) * 1000.0 <= timeout_ms:
        wins = backend.list_windows()
        for w in wins:
            if w.window_id == window_id and regex.search(w.title):
                return {"ok": True, "resumed": True, "matched_in": "window_title", "elapsed_ms": int((time.time() - start) * 1000), "reason": reason}
        snap = backend.snapshot_semantic(window_id)
        compiled = perception.compile_tree(
            window_id=window_id, nodes=snap.nodes, p_cfg=cfg.perception, s_cfg=cfg.security, force_full=True
        )
        if regex.search(compiled.compact_text):
            return {"ok": True, "resumed": True, "matched_in": "semantic_tree", "state_id": snap.state_id, "elapsed_ms": int((time.time() - start) * 1000), "reason": reason}
        poll_fn(0.1)

    return {"ok": False, "resumed": False, "error": "HANDOFF_TIMEOUT", "reason": reason, "elapsed_ms": timeout_ms}


def generate_bezier_points(x0: int, y0: int, x1: int, y1: int, steps: int = 12) -> list[tuple[int, int]]:
    steps = max(2, steps)
    cx = (x0 + x1) / 2.0
    cy = (y0 + y1) / 2.0 - min(40.0, math.hypot(x1 - x0, y1 - y0) * 0.08)
    pts: list[tuple[int, int]] = []
    for i in range(steps + 1):
        t = i / float(steps)
        u = t * t * (3.0 - 2.0 * t)
        x = (1 - u) ** 2 * x0 + 2 * (1 - u) * u * cx + u**2 * x1
        y = (1 - u) ** 2 * y0 + 2 * (1 - u) * u * cy + u**2 * y1
        pts.append((int(round(x)), int(round(y))))
    return pts


def validate_file_dialog_path(file_path: str, mode: str = "open") -> tuple[bool, str]:
    expanded = os.path.expanduser(file_path)
    p = Path(expanded)
    if mode == "open" and not p.exists():
        return False, f"File does not exist on disk: {expanded}"
    if mode == "save" and not p.parent.exists():
        return False, f"Target parent directory does not exist: {p.parent}"
    return True, str(p.resolve()) if p.exists() else str(p)
