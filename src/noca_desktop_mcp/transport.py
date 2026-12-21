"""Thread-safe HTTP/1.1 Keep-Alive connection pool with cached SSLContext.

Eliminates per-request TCP + TLS handshakes and repeated CA cert file reads
across NOCA Computer (:8000), Browser (:8001), and Terminal (:8002) controllers.
Pure Python 3.11+ stdlib only (zero external dependencies).
"""

from __future__ import annotations

import http.client
import json
import queue
import ssl
import threading
import urllib.parse
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class HttpResponse:
    status: int
    headers: dict[str, str]
    body: bytes
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.error is None and 200 <= self.status < 300


class KeepAliveHttpPool:
    """Bounded per-origin HTTP/1.1 Keep-Alive pool with automatic stale-socket retry."""

    def __init__(self, max_idle_per_origin: int = 8) -> None:
        self._max_idle = max(1, max_idle_per_origin)
        self._pools: dict[tuple[str, str, int, str, bool], queue.LifoQueue[http.client.HTTPConnection]] = {}
        self._ssl_cache: dict[tuple[str, bool], ssl.SSLContext] = {}
        self._lock = threading.Lock()

    def _get_ssl_context(self, ca_cert: str, allow_self_signed: bool) -> ssl.SSLContext:
        key = (ca_cert, allow_self_signed)
        ctx = self._ssl_cache.get(key)
        if ctx is not None:
            return ctx
        with self._lock:
            ctx = self._ssl_cache.get(key)
            if ctx is None:
                if ca_cert:
                    ctx = ssl.create_default_context(cafile=ca_cert)
                elif allow_self_signed:
                    ctx = ssl.create_default_context()
                    ctx.check_hostname = False
                    ctx.verify_mode = ssl.CERT_NONE
                else:
                    ctx = ssl.create_default_context()
                self._ssl_cache[key] = ctx
            return ctx

    def _pool_for(
        self, key: tuple[str, str, int, str, bool]
    ) -> queue.LifoQueue[http.client.HTTPConnection]:
        q = self._pools.get(key)
        if q is not None:
            return q
        with self._lock:
            q = self._pools.get(key)
            if q is None:
                q = queue.LifoQueue(maxsize=self._max_idle)
                self._pools[key] = q
            return q

    def _new_conn(
        self,
        scheme: str,
        host: str,
        port: int,
        timeout: float,
        ca_cert: str,
        allow_self_signed: bool,
    ) -> http.client.HTTPConnection:
        if scheme == "https":
            allow_insecure = allow_self_signed and host in {"127.0.0.1", "localhost", "::1"}
            ctx = self._get_ssl_context(ca_cert, allow_insecure)
            return http.client.HTTPSConnection(host, port, timeout=timeout, context=ctx)
        return http.client.HTTPConnection(host, port, timeout=timeout)

    def request(
        self,
        *,
        base_url: str,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
        bearer_token: str = "",
        timeout: float = 20.0,
        ca_cert: str = "",
        allow_self_signed: bool = False,
    ) -> HttpResponse:
        parsed = urllib.parse.urlsplit(base_url.rstrip("/"))
        scheme = (parsed.scheme or "http").lower()
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or (443 if scheme == "https" else 80)
        full_path = (parsed.path.rstrip("/") + path) if parsed.path else path

        headers = {
            "Accept": "application/json",
            "Connection": "keep-alive",
        }
        if bearer_token:
            headers["Authorization"] = f"Bearer {bearer_token}"
        body_bytes: bytes | None = None
        if payload is not None:
            body_bytes = json.dumps(payload, separators=(",", ":")).encode("utf-8")
            headers["Content-Type"] = "application/json"

        pool_key = (scheme, host, port, ca_cert, allow_self_signed)
        pool = self._pool_for(pool_key)

        # Up to 2 attempts: first may reuse an idle keep-alive socket that the server closed.
        last_exc: Exception | None = None
        for attempt in range(2):
            reused = False
            conn: http.client.HTTPConnection | None = None
            if attempt == 0:
                try:
                    conn = pool.get_nowait()
                    conn.timeout = timeout
                    if conn.sock is not None:
                        conn.sock.settimeout(timeout)
                    reused = True
                except queue.Empty:
                    conn = None
            if conn is None:
                conn = self._new_conn(
                    scheme, host, port, timeout, ca_cert, allow_self_signed
                )
            try:
                conn.request(method, full_path, body=body_bytes, headers=headers)
                resp = conn.getresponse()
                raw = resp.read()
                resp_headers = {k.lower(): v for k, v in resp.getheaders()}
                should_close = resp.will_close or (
                    resp_headers.get("connection", "").lower() == "close"
                )
                if should_close:
                    conn.close()
                else:
                    try:
                        pool.put_nowait(conn)
                    except queue.Full:
                        conn.close()
                return HttpResponse(status=resp.status, headers=resp_headers, body=raw)
            except (
                http.client.RemoteDisconnected,
                http.client.BadStatusLine,
                http.client.CannotSendRequest,
                BrokenPipeError,
                ConnectionResetError,
            ) as exc:
                last_exc = exc
                try:
                    conn.close()
                except Exception:
                    pass
                if reused and attempt == 0:
                    continue
                return HttpResponse(status=0, headers={}, body=b"", error=str(exc))
            except Exception as exc:
                last_exc = exc
                try:
                    conn.close()
                except Exception:
                    pass
                return HttpResponse(status=0, headers={}, body=b"", error=str(exc))
        return HttpResponse(
            status=0, headers={}, body=b"", error=str(last_exc or "CONNECTION_ERROR")
        )

    def close_all(self) -> None:
        with self._lock:
            for pool in self._pools.values():
                while True:
                    try:
                        c = pool.get_nowait()
                        c.close()
                    except queue.Empty:
                        break
            self._pools.clear()


# Process-wide shared pool so all backends and sibling controllers reuse keep-alive sockets.
SHARED_HTTP_POOL = KeepAliveHttpPool()
