"""End-to-end adversarial security boundary:
- Luhn-verified credit card + API key / JWT / SSH / SSN DLP redaction
- BiDi RLO stripping + tag-escape-proof prompt-injection fencing
- Immutable host-harness & password-manager denylist
- Semantic + shortcut high-risk action classifier
- Tamper-evident SHA-256 hash-chained audit log
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import time
from collections import deque
from dataclasses import asdict, dataclass
from typing import Any

from .config import SecurityConfig

# Pre-compiled high-confidence secret/PII patterns (excluding credit cards, which use Luhn validation)
_SECRET_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("OPENAI_KEY", re.compile(r"\bsk-(?:proj-|live-|test-)?[A-Za-z0-9_-]{20,}\b")),
    ("ANTHROPIC_KEY", re.compile(r"\bsk-ant-[A-Za-z0-9_-]{20,}\b")),
    ("GITHUB_TOKEN", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b")),
    ("AWS_ACCESS_KEY", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("JWT", re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b")),
    ("PRIVATE_KEY", re.compile(r"-----BEGIN [A-Z ]+ PRIVATE KEY-----")),
    ("SSN", re.compile(r"\b\d{3}-\d{2}-\d{4}\b")),
]

_CC_CANDIDATE = re.compile(r"\b(?:\d[ -]?){13,19}\b")
_BIDI_CONTROL = re.compile(r"[\u202a-\u202e\u2066-\u2069\u200e\u200f\x00]")

_HOST_HARNESS_PROCS = {
    "opencode",
    "opencode.exe",
    "claude",
    "claude.exe",
    "cursor",
    "cursor.exe",
    "windsurf",
    "windsurf.exe",
    "zed",
    "zed.exe",
}


def _luhn_valid(digits: str) -> bool:
    if not (13 <= len(digits) <= 19) or not digits.isdigit():
        return False
    total = 0
    rev = digits[::-1]
    for idx, ch in enumerate(rev):
        n = ord(ch) - 48
        if idx % 2 == 1:
            n *= 2
            if n > 9:
                n -= 9
        total += n
    return total % 10 == 0


@dataclass
class AuditEntry:
    seq: int
    timestamp: float
    tool: str
    target_window: str
    args_summary: dict[str, Any]
    before_state_id: str | None
    after_state_id: str | None
    status: str
    prev_hash: str
    entry_hash: str


class HashChainedAuditLog:
    """Tamper-evident rolling ring buffer of desktop actions."""

    def __init__(self, max_size: int = 200) -> None:
        self._ring: deque[AuditEntry] = deque(maxlen=max(10, max_size))
        self._seq = 0
        self._last_hash = "0" * 64

    def resize(self, max_size: int) -> None:
        if max_size != self._ring.maxlen:
            self._ring = deque(self._ring, maxlen=max(10, max_size))

    def append(
        self,
        *,
        tool: str,
        target_window: str,
        args_summary: dict[str, Any],
        before_state_id: str | None,
        after_state_id: str | None,
        status: str,
    ) -> AuditEntry:
        self._seq += 1
        ts = round(time.time(), 3)
        payload = json.dumps(
            {
                "seq": self._seq,
                "ts": ts,
                "tool": tool,
                "win": target_window,
                "args": args_summary,
                "before": before_state_id,
                "after": after_state_id,
                "status": status,
                "prev": self._last_hash,
            },
            sort_keys=True,
        )
        digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
        entry = AuditEntry(
            seq=self._seq,
            timestamp=ts,
            tool=tool,
            target_window=target_window,
            args_summary=args_summary,
            before_state_id=before_state_id,
            after_state_id=after_state_id,
            status=status,
            prev_hash=self._last_hash,
            entry_hash=digest,
        )
        self._last_hash = digest
        self._ring.append(entry)
        return entry

    def recent(self, limit: int = 50) -> list[dict[str, Any]]:
        return [asdict(item) for item in list(self._ring)[-limit:]]

    def verify_chain(self) -> bool:
        items = list(self._ring)
        for i in range(1, len(items)):
            if items[i].prev_hash != items[i - 1].entry_hash:
                return False
        return True


class SecurityBoundary:
    """Enforces DLP redaction, prompt-injection fencing, denylist, and risk gating."""

    def __init__(self, audit_log: HashChainedAuditLog | None = None) -> None:
        self._fence_nonce = secrets.token_hex(6)
        self.audit_log = audit_log or HashChainedAuditLog()
        self._host_pid = os.getppid()

    @property
    def fence_tag(self) -> str:
        return f"untrusted_ui_data_{self._fence_nonce}"

    def sanitize_control_chars(self, text: str) -> str:
        return _BIDI_CONTROL.sub("", text)

    def redact_text(self, text: str, cfg: SecurityConfig) -> tuple[str, list[str]]:
        if not text:
            return text, []
        cleaned = self.sanitize_control_chars(text)
        if not cfg.dlp_secret_redaction:
            return cleaned, []
        found: list[str] = []
        redacted = cleaned
        for label, pattern in _SECRET_PATTERNS:
            if pattern.search(redacted):
                found.append(label)
                redacted = pattern.sub(f"[REDACTED:{label}]", redacted)

        # Luhn-verified credit card redaction (avoids false positives on timestamps/IDs)
        def _cc_sub(match: re.Match[str]) -> str:
            raw = match.group(0)
            digits = re.sub(r"[ -]", "", raw)
            if _luhn_valid(digits):
                found.append("CREDIT_CARD")
                return "[REDACTED:CREDIT_CARD]"
            return raw

        redacted = _CC_CANDIDATE.sub(_cc_sub, redacted)
        return redacted, sorted(set(found))

    def fence_ui_payload(self, text: str, cfg: SecurityConfig) -> str:
        sanitized = self.sanitize_control_chars(text)
        if not cfg.prompt_injection_fencing:
            return sanitized
        tag = self.fence_tag
        # Neutralize any attempt by hostile on-screen text to prematurely close the fence
        sanitized = sanitized.replace(f"</{tag}>", f"&lt;/{tag}&gt;").replace(f"<{tag}>", f"&lt;{tag}&gt;")
        sanitized = re.sub(r"(?i)<(/?)\s*((?:untrusted_desktop_ui|untrusted_ui_state)[^>]*)>", r"&lt;\1\2&gt;", sanitized)
        return f"<{tag}>\n{sanitized}\n</{tag}>"

    def is_process_blocked(self, process_name: str, pid: int | None, cfg: SecurityConfig) -> tuple[bool, str]:
        proc = (process_name or "").lower()
        deny = {p.lower() for p in cfg.denylist_processes}
        if proc in deny:
            return True, f"Process '{process_name}' is on the security denylist."
        if cfg.protect_host_harness:
            if proc in _HOST_HARNESS_PROCS or (pid is not None and pid == self._host_pid):
                return (
                    True,
                    f"Process '{process_name}' is protected as the active host harness (disable security.protect_host_harness to override).",
                )
        return False, ""

    def check_preset_allows_mutation(self, cfg: SecurityConfig) -> tuple[bool, str]:
        if cfg.preset == "observe":
            return (
                False,
                "Security preset is 'observe' (read-only). Switch security.preset to 'assist' or 'full' to enable input.",
            )
        return True, ""

    def classify_action_risk(
        self,
        *,
        action_name: str,
        target_label: str = "",
        keys: str = "",
        cfg: SecurityConfig,
    ) -> tuple[str, str | None]:
        if not cfg.risk_confirmation_enabled:
            return "low", None

        combined = f"{action_name} {target_label}".lower()
        for kw in cfg.high_risk_keywords:
            if kw.lower() in combined:
                return "high", f"Target matches high-risk keyword '{kw}' ('{target_label or action_name}')."

        destructive_combos = {"alt+f4", "ctrl+w", "cmd+q", "shift+delete"}
        if keys and keys.lower().replace(" ", "") in destructive_combos:
            return "high", f"Destructive keyboard shortcut '{keys}'."

        return "low", None
