"""Unbypassable Out-of-Band (OOB) Cryptographic Human Approval Gate.

When enabled (`security.require_oob_approval = True`), high-risk actions (Delete, Pay, Send, sudo)
CANNOT be self-approved by the LLM passing `confirm_high_risk=True`. Instead:
  1. The MCP server issues a single-use, time-bounded `challenge_id` bound to (window_id, action, ref, label).
  2. A human approves out-of-band (via `noca-desktop-mcp approve <challenge_id>` or native OS dialog),
     which computes an HMAC-SHA256 token using an owner-only (0600) local secret key inaccessible to the LLM.
  3. The agent submits the human-signed `approval_token`; verification checks constant-time HMAC,
     exact argument binding, TTL expiry, and single-use consumption (no replay).

Storage is initialized lazily on first challenge/signing so read-only or locked-down hosts
(low-integrity sandboxes, Controlled Folder Access, read-only profiles) can still start the server.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass
class ApprovalChallenge:
    challenge_id: str
    window_id: str
    action: str
    ref: str
    target_label: str
    expires_at: float
    reason: str


class ApprovalGate:
    def __init__(self, state_dir: str | Path | None = None, ttl_sec: int = 120) -> None:
        self._preferred_base = (
            Path(state_dir) if state_dir else Path.home() / ".noca-mcp"
        )
        self._base: Path | None = None
        self._pending_path: Path | None = None
        self._secret_path: Path | None = None
        self._ttl_sec = ttl_sec
        self._pending: dict[str, ApprovalChallenge] = {}
        self._consumed: set[str] = set()
        self._secret: bytes | None = None

    def _ensure_storage(self) -> None:
        """Create the state directory + owner-only HMAC key lazily, falling back to a temp dir if unwritable."""
        if self._base is not None and self._secret is not None:
            return
        candidates = [
            self._preferred_base,
            Path(tempfile.gettempdir()) / "noca-mcp-approvals",
        ]
        last_err: Exception | None = None
        for cand in candidates:
            try:
                cand.mkdir(parents=True, exist_ok=True)
                secret_path = cand / ".approval_hmac_key"
                if secret_path.exists():
                    secret = secret_path.read_bytes()
                    if not secret:
                        raise ValueError("empty approval HMAC key file")
                else:
                    secret = secrets.token_bytes(32)
                    secret_path.write_bytes(secret)
                    try:
                        os.chmod(secret_path, 0o600)
                    except Exception:
                        pass
                pending_path = cand / "pending_approvals.json"
                # Verify the directory is actually writable before committing to it.
                probe = cand / f".write-probe-{secrets.token_hex(4)}"
                probe.write_text("", encoding="utf-8")
                try:
                    probe.unlink()
                except Exception:
                    pass
                self._base = cand
                self._secret_path = secret_path
                self._pending_path = pending_path
                self._secret = secret
                return
            except Exception as exc:
                last_err = exc
                continue
        raise PermissionError(
            f"Unable to initialize approval state storage: {last_err}"
        )

    def _binding_payload(
        self,
        challenge_id: str,
        window_id: str,
        action: str,
        ref: str,
        target_label: str,
    ) -> bytes:
        return f"{challenge_id}|{window_id}|{action}|{ref}|{target_label}".encode(
            "utf-8"
        )

    def create_challenge(
        self,
        *,
        window_id: str,
        action: str,
        ref: str,
        target_label: str,
        reason: str,
    ) -> ApprovalChallenge:
        self._ensure_storage()
        cid = f"apr_{secrets.token_hex(6)}"
        ch = ApprovalChallenge(
            challenge_id=cid,
            window_id=window_id,
            action=action,
            ref=ref,
            target_label=target_label,
            expires_at=time.time() + self._ttl_sec,
            reason=reason,
        )
        self._pending[cid] = ch
        self._persist_pending()
        return ch

    def _persist_pending(self) -> None:
        self._ensure_storage()
        assert self._pending_path is not None
        now = time.time()
        active = {
            cid: {
                "challenge_id": c.challenge_id,
                "window_id": c.window_id,
                "action": c.action,
                "ref": c.ref,
                "target_label": c.target_label,
                "expires_at": c.expires_at,
                "reason": c.reason,
            }
            for cid, c in self._pending.items()
            if c.expires_at > now
        }
        tmp = self._pending_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(active, indent=2), encoding="utf-8")
        try:
            os.chmod(tmp, 0o600)
        except Exception:
            pass
        os.replace(tmp, self._pending_path)

    def human_sign_approval(self, challenge_id: str) -> str:
        """Called ONLY by the human out-of-band CLI/UI to sign a pending challenge."""
        self._ensure_storage()
        ch = self._pending.get(challenge_id)
        if ch is None:
            raise KeyError(f"Unknown approval challenge '{challenge_id}'.")
        if time.time() > ch.expires_at:
            raise ValueError(f"Approval challenge '{challenge_id}' has expired.")
        assert self._secret is not None
        payload = self._binding_payload(
            ch.challenge_id, ch.window_id, ch.action, ch.ref, ch.target_label
        )
        sig = hmac.new(self._secret, payload, hashlib.sha256).hexdigest()
        return f"{challenge_id}.{sig}"

    def verify_and_consume(
        self,
        *,
        token: str,
        window_id: str,
        action: str,
        ref: str,
        target_label: str,
    ) -> tuple[bool, str]:
        if not token or "." not in token:
            return False, "Missing or malformed out-of-band human approval_token."
        cid, provided_sig = token.split(".", 1)
        if cid in self._consumed:
            return (
                False,
                f"Approval token '{cid}' was already consumed (replay blocked).",
            )
        ch = self._pending.get(cid)
        if ch is None:
            return False, f"Unknown approval challenge '{cid}'."
        if time.time() > ch.expires_at:
            return False, f"Approval challenge '{cid}' expired."
        # Strict exact-call argument binding check
        if (ch.window_id, ch.action, ch.ref, ch.target_label) != (
            window_id,
            action,
            ref,
            target_label,
        ):
            return (
                False,
                "Approval token argument mismatch (target/action changed after approval).",
            )
        if self._secret is None:
            return False, "Approval gate has no signing key."
        expected_sig = hmac.new(
            self._secret,
            self._binding_payload(cid, window_id, action, ref, target_label),
            hashlib.sha256,
        ).hexdigest()
        if not hmac.compare_digest(provided_sig, expected_sig):
            return False, "Invalid HMAC signature on approval_token."
        self._consumed.add(cid)
        self._pending.pop(cid, None)
        self._persist_pending()
        return True, "ok"
