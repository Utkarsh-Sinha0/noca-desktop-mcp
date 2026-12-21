"""Multi-signal fuzzy semantic element matcher for self-healing UI targeting and zero-token replay."""

from __future__ import annotations

import difflib
import re
from dataclasses import dataclass
from typing import Any


@dataclass
class MatchCandidate:
    box_id: int
    ref: str
    name: str
    role: str
    score: float
    reason: str
    entry: dict[str, Any]


def _normalize(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s]", " ", text.lower())).strip()


def _role_compatible(wanted: str, actual: str) -> float:
    if not wanted:
        return 1.0
    w, a = wanted.lower(), actual.lower()
    if w == a:
        return 1.0
    groups = [
        {"button", "menuitem", "hyperlink", "link", "tabitem"},
        {"edit", "textbox", "input", "combobox", "document"},
        {"listitem", "treeitem", "row", "cell", "option"},
        {"checkbox", "radiobutton", "toggle", "switch"},
    ]
    for g in groups:
        if w in g and a in g:
            return 0.85
    return 0.25


_ACTION_ALIASES = {
    "press": {"press", "invoke"},
    "invoke": {"invoke", "press"},
    "set_text": {"set_text", "set_value"},
    "set_value": {"set_value", "set_text"},
}


def find_best_control(
    *,
    box_map: dict[int, dict[str, Any]],
    target_name: str,
    target_role: str = "",
    required_action: str = "",
    min_score: float = 0.55,
) -> list[MatchCandidate]:
    """Rank controls using exact -> normalized substring -> token Jaccard + SequenceMatcher + role compatibility."""
    norm_target = _normalize(target_name)
    target_tokens = set(norm_target.split()) if norm_target else set()
    candidates: list[MatchCandidate] = []

    for bid, entry in box_map.items():
        name = str(entry.get("name") or "")
        role = str(entry.get("role") or "")
        actions = [str(a).lower() for a in (entry.get("actions") or [])]
        if required_action and actions:
            wanted = required_action.lower()
            allowed = _ACTION_ALIASES.get(wanted, {wanted})
            if not any(a in allowed for a in actions):
                continue

        role_score = _role_compatible(target_role, role)
        if role_score < 0.5 and target_role:
            continue

        norm_name = _normalize(name)
        if not norm_target:
            text_score = 0.5
            reason = "role_match"
        elif norm_name == norm_target:
            text_score = 1.0
            reason = "exact_normalized"
        elif norm_target in norm_name or (norm_name and norm_name in norm_target):
            text_score = 0.90
            reason = "substring_match"
        else:
            name_tokens = set(norm_name.split())
            jaccard = (
                len(target_tokens & name_tokens)
                / float(len(target_tokens | name_tokens))
                if (target_tokens | name_tokens)
                else 0.0
            )
            seq = difflib.SequenceMatcher(None, norm_target, norm_name).ratio()
            text_score = max(jaccard, seq)
            reason = "fuzzy_similarity"

        final_score = round(0.75 * text_score + 0.25 * role_score, 4)
        if final_score >= min_score:
            candidates.append(
                MatchCandidate(
                    box_id=bid,
                    ref=str(entry.get("ref") or ""),
                    name=name,
                    role=role,
                    score=final_score,
                    reason=reason,
                    entry=entry,
                )
            )

    candidates.sort(key=lambda c: c.score, reverse=True)
    return candidates
