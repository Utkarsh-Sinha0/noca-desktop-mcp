"""Unified Security Gatekeeper & DLP Payload Middleware.

Centralizes high-risk action classification, out-of-band HMAC approval checks,
and recursive DLP secret redaction across desktop_act, desktop_input,
browser_bridge, and terminal_exec so every tool enforces identical guardrails.
"""

from __future__ import annotations

from typing import Any

from .approval import ApprovalGate
from .config import SecurityConfig
from .security import SecurityBoundary


class ActionGatekeeper:
    """Single source of truth for risk gating and DLP redaction across all tools."""

    def __init__(self, security: SecurityBoundary, approvals: ApprovalGate) -> None:
        self._security = security
        self._approvals = approvals

    def check_high_risk(
        self,
        *,
        window_id: str,
        action: str,
        ref: str,
        target_label: str,
        keys: str = "",
        confirm_high_risk: bool = False,
        approval_token: str | None = None,
        cfg: SecurityConfig,
    ) -> tuple[bool, str, dict[str, Any] | None]:
        """Return (allowed, risk_level, error_payload_or_none)."""
        risk, risk_reason = self._security.classify_action_risk(
            action_name=action,
            target_label=target_label,
            keys=keys,
            cfg=cfg,
        )
        if risk != "high":
            return True, risk, None

        if cfg.require_oob_approval:
            if not approval_token:
                ch = self._approvals.create_challenge(
                    window_id=window_id,
                    action=action,
                    ref=ref,
                    target_label=target_label,
                    reason=risk_reason or "High-risk action",
                )
                return (
                    False,
                    risk,
                    {
                        "ok": False,
                        "error": "OOB_APPROVAL_REQUIRED",
                        "challenge_id": ch.challenge_id,
                        "message": (
                            f"{risk_reason} Out-of-band human approval required "
                            f"(cannot be self-approved by LLM). Run: noca-desktop-mcp approve {ch.challenge_id}"
                        ),
                    },
                )
            ok_tok, tok_msg = self._approvals.verify_and_consume(
                token=str(approval_token),
                window_id=window_id,
                action=action,
                ref=ref,
                target_label=target_label,
            )
            if not ok_tok:
                return (
                    False,
                    risk,
                    {
                        "ok": False,
                        "error": "OOB_APPROVAL_INVALID",
                        "message": tok_msg,
                    },
                )
            return True, risk, None

        if not confirm_high_risk:
            return (
                False,
                risk,
                {
                    "ok": False,
                    "error": "HIGH_RISK_CONFIRMATION_REQUIRED",
                    "message": f"{risk_reason} Re-call with confirm_high_risk=true after user approval.",
                },
            )
        return True, risk, None

    def redact_recursive(
        self, obj: Any, cfg: SecurityConfig
    ) -> tuple[Any, list[str]]:
        """Recursively redact secrets in nested dicts/lists/strings."""
        found: list[str] = []
        if isinstance(obj, str):
            red, kinds = self._security.redact_text(obj, cfg)
            if kinds:
                found.extend(kinds)
            return red, found
        if isinstance(obj, list):
            out_l = []
            for item in obj:
                r, k = self.redact_recursive(item, cfg)
                out_l.append(r)
                if k:
                    found.extend(k)
            return out_l, found
        if isinstance(obj, dict):
            out_d = {}
            for key, val in obj.items():
                r, k = self.redact_recursive(val, cfg)
                out_d[key] = r
                if k:
                    found.extend(k)
            return out_d, found
        return obj, found
