"""Optional sibling NVIDIA NOCA controller clients (Browser :8001 CDP, Terminal :8002)
and durable Commit-Sink Write-Ahead Log (CommitWal) for irreversible actions.

Zero external dependencies (Python 3.11+ stdlib only). Degrades gracefully when
sibling controllers are not running so Computer Controller (:8000) always works standalone.
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from .transport import SHARED_HTTP_POOL


class _BaseNocaHttpClient:
    """Shared Keep-Alive HTTPS + Bearer token transport for NOCA sibling controllers."""

    def __init__(self, cfg_getter: Any, url_attr: str, token_env_attr: str) -> None:
        self._cfg_getter = cfg_getter
        self._url_attr = url_attr
        self._token_env_attr = token_env_attr

    def _base_url(self) -> str:
        cfg = self._cfg_getter().backends
        return str(getattr(cfg, self._url_attr, "") or "").rstrip("/")

    def _token(self) -> str:
        cfg = self._cfg_getter().backends
        primary_env = str(getattr(cfg, self._token_env_attr, "") or "")
        return os.environ.get(primary_env) or os.environ.get(cfg.noca_token_env, "")

    def request(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
        timeout_sec: float | None = None,
    ) -> dict[str, Any]:
        base = self._base_url()
        if not base:
            return {
                "ok": False,
                "error": "CONTROLLER_NOT_CONFIGURED",
                "message": f"Backend URL '{self._url_attr}' is not configured.",
            }
        cfg = self._cfg_getter().backends
        resp = SHARED_HTTP_POOL.request(
            base_url=base,
            method=method,
            path=path,
            payload=payload,
            bearer_token=self._token(),
            timeout=float(timeout_sec or cfg.request_timeout_sec),
            ca_cert=cfg.noca_ca_cert,
            allow_self_signed=cfg.allow_self_signed_loopback,
        )
        if resp.error is not None:
            return {
                "ok": False,
                "error": "CONTROLLER_UNAVAILABLE",
                "message": f"Sibling controller at {base} is unreachable: {resp.error}",
            }
        body_text = resp.body.decode("utf-8", errors="replace")
        try:
            parsed = json.loads(body_text) if body_text.strip() else {}
        except Exception:
            parsed = None
        if isinstance(parsed, dict):
            parsed.setdefault("ok", resp.ok)
            if not resp.ok:
                parsed.setdefault("http_status", resp.status)
            return parsed
        if resp.ok:
            return {"ok": True, "data": parsed}
        return {
            "ok": False,
            "error": f"HTTP_{resp.status}",
            "message": body_text or f"HTTP {resp.status}",
        }

    def health(self) -> dict[str, Any]:
        res = self.request("GET", "/health/ready", timeout_sec=3.0)
        if not res.get("ok") and res.get("error") == "HTTP_404":
            res = self.request("GET", "/health", timeout_sec=3.0)
        return res


class NocaBrowserClient(_BaseNocaHttpClient):
    """Client for NVIDIA NOCA Browser Controller (:8001, browser-use / CDP)."""

    def __init__(self, cfg_getter: Any) -> None:
        super().__init__(cfg_getter, "noca_browser_url", "noca_browser_token_env")

    def execute(self, op: str, args: dict[str, Any]) -> dict[str, Any]:
        if op == "health":
            return self.health()
        if op == "navigate":
            return self.request("POST", "/browser/navigate", {"url": str(args.get("url", ""))})
        if op == "snapshot":
            return self.request(
                "POST",
                "/browser/snapshot",
                {
                    "include_shadow_dom": bool(args.get("include_shadow_dom", True)),
                    "max_nodes": int(args.get("max_nodes", 300)),
                },
            )
        if op == "act":
            return self.request(
                "POST",
                "/browser/act",
                {
                    "action": str(args.get("action", "click")),
                    "selector": args.get("selector"),
                    "ref": args.get("ref"),
                    "text": args.get("text"),
                    "idempotency_key": str(uuid.uuid4()),
                },
            )
        if op == "evaluate":
            return self.request("POST", "/browser/evaluate", {"expression": str(args.get("expression", ""))})
        if op == "tabs":
            return self.request("GET", "/browser/tabs")
        if op == "console":
            return self.request("GET", "/browser/console")
        return {"ok": False, "error": "UNSUPPORTED_BROWSER_OP", "message": f"Unknown browser op '{op}'."}


class NocaTerminalClient(_BaseNocaHttpClient):
    """Client for NVIDIA NOCA Terminal Controller (:8002, persistent Bash/PowerShell + FS)."""

    def __init__(self, cfg_getter: Any) -> None:
        super().__init__(cfg_getter, "noca_terminal_url", "noca_terminal_token_env")

    def execute(self, op: str, args: dict[str, Any]) -> dict[str, Any]:
        if op == "health":
            return self.health()
        if op == "run":
            return self.request(
                "POST",
                "/terminal/exec",
                {
                    "command": str(args.get("command", "")),
                    "cwd": args.get("cwd"),
                    "timeout_ms": int(args.get("timeout_ms", 30000)),
                    "idempotency_key": str(uuid.uuid4()),
                },
            )
        if op == "read_file":
            return self.request(
                "POST",
                "/fs/read",
                {
                    "path": str(args.get("path", "")),
                    "max_bytes": int(args.get("max_bytes", 65536)),
                },
            )
        if op == "write_file":
            return self.request(
                "POST",
                "/fs/write",
                {
                    "path": str(args.get("path", "")),
                    "content": str(args.get("content", "")),
                },
            )
        if op == "list_dir":
            return self.request("POST", "/fs/list", {"path": str(args.get("path", "."))})
        return {"ok": False, "error": "UNSUPPORTED_TERMINAL_OP", "message": f"Unknown terminal op '{op}'."}


class CommitWal:
    """Durable Write-Ahead Log (PENDING -> COMMITTED/FAILED) for irreversible commit sinks.

    Lazily initializes storage and falls back to the OS temp directory when the
    user's home directory is not writable (e.g., Windows Low-Integrity ACLs).
    """

    def __init__(self, state_dir: Path | None = None) -> None:
        self._preferred_dir = state_dir or (Path.home() / ".noca-mcp")
        self._wal_path: Path | None = None
        self._records: list[dict[str, Any]] = []
        self._lock = threading.Lock()

    def _ensure_path(self) -> Path | None:
        if self._wal_path is not None:
            return self._wal_path
        candidates = [
            self._preferred_dir,
            Path(tempfile.gettempdir()) / "noca-mcp-wal",
        ]
        for base in candidates:
            try:
                base.mkdir(parents=True, exist_ok=True)
                p = base / "commit_wal.jsonl"
                with p.open("a", encoding="utf-8") as f:
                    f.write("")
                self._wal_path = p
                return p
            except OSError:
                continue
        return None

    def begin(self, *, tool: str, target: str, summary: str) -> str:
        tx_id = f"tx_{uuid.uuid4().hex[:12]}"
        rec = {
            "tx_id": tx_id,
            "state": "PENDING",
            "tool": tool,
            "target": target,
            "summary": summary[:200],
            "ts": round(time.time(), 3),
        }
        self._append(rec)
        return tx_id

    def finish(self, tx_id: str, *, ok: bool, detail: str = "") -> None:
        rec = {
            "tx_id": tx_id,
            "state": "COMMITTED" if ok else "FAILED",
            "detail": detail[:200],
            "ts": round(time.time(), 3),
        }
        self._append(rec)

    def _append(self, rec: dict[str, Any]) -> None:
        with self._lock:
            self._records.append(rec)
            if len(self._records) > 500:
                self._records = self._records[-500:]
            p = self._ensure_path()
            if p is not None:
                try:
                    with p.open("a", encoding="utf-8") as f:
                        f.write(json.dumps(rec, separators=(",", ":")) + "\n")
                except OSError:
                    pass

    def recent(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._records[-limit:])
