"""Regression & unit tests for zero-friction onboarding, NOCA quirk mitigations,
skip_post_snapshot latency optimization, unified browser/terminal sibling controllers,
and durable commit-sink WAL."""

from __future__ import annotations

import base64
import json
import tempfile
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from typing import Any

from noca_desktop_mcp.attach import attach_to_harness
from noca_desktop_mcp.backend import (
    ActionResponse,
    DesktopBackend,
    NocaStandaloneBackend,
    SnapshotResponse,
    WindowInfo,
)
from noca_desktop_mcp.config import PROFILES, ConfigManager
from noca_desktop_mcp.controllers import CommitWal
from noca_desktop_mcp.server import NocaMcpServer
from noca_desktop_mcp.setup_wizard import run_setup


class _CountingMockBackend(DesktopBackend):
    def __init__(self) -> None:
        self.snapshot_calls = 0
        self.action_calls = 0

    def health(self) -> dict[str, Any]:
        return {"ok": True, "ready": True}

    def list_windows(self) -> list[WindowInfo]:
        return [
            WindowInfo(
                window_id="w_note",
                title="Untitled - Notepad",
                process_name="notepad.exe",
                pid=1001,
                monitor=1,
                focused=True,
            )
        ]

    def snapshot_semantic(self, window_id: str) -> SnapshotResponse:
        self.snapshot_calls += 1
        return SnapshotResponse(
            state_id=f"st_{self.snapshot_calls}",
            window_id=window_id,
            nodes=[
                {
                    "ref": "@e1",
                    "role": "Button",
                    "name": "Save",
                    "bounds": {"x": 10, "y": 10, "w": 60, "h": 24},
                    "actions": ["press", "invoke"],
                },
                {
                    "ref": "@e2",
                    "role": "Button",
                    "name": "Delete All",
                    "bounds": {"x": 80, "y": 10, "w": 80, "h": 24},
                    "actions": ["press", "invoke"],
                },
            ],
            captured_at=1.0,
        )

    def semantic_action(self, **kwargs: Any) -> ActionResponse:
        self.action_calls += 1
        return ActionResponse(
            ok=True,
            status="executed",
            successor_state_id=f"succ_{self.action_calls}",
        )

    def screenshot(self, window_id: str | None = None) -> tuple[bytes, str]:
        return b"\x89PNG\r\n\x1a\n", "vis_1"

    def pointer_action(self, **kwargs: Any) -> ActionResponse:
        return ActionResponse(ok=True, status="executed")

    def drag_sequence(self, **kwargs: Any) -> ActionResponse:
        return ActionResponse(ok=True, status="executed")

    def keyboard_action(self, **kwargs: Any) -> ActionResponse:
        return ActionResponse(ok=True, status="executed")

    def scroll_action(self, **kwargs: Any) -> ActionResponse:
        return ActionResponse(ok=True, status="executed")


class TestZeroFrictionAndUnifiedStack(unittest.TestCase):
    def test_01_skip_post_snapshot_single_and_macro(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg = ConfigManager(profile="gemini-neon")
            backend = _CountingMockBackend()
            srv = NocaMcpServer(
                cfg, backend=backend, lease_file=str(Path(td) / "lease.json")
            )

            srv.handle_jsonrpc(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {
                        "name": "desktop_state",
                        "arguments": {"window_id": "w_note"},
                    },
                }
            )
            self.assertEqual(backend.snapshot_calls, 1)

            res = srv.handle_jsonrpc(
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {
                        "name": "desktop_act",
                        "arguments": {
                            "window_id": "w_note",
                            "ref": "@e1",
                            "action": "press",
                            "skip_post_snapshot": True,
                        },
                    },
                }
            )
            body = json.loads(res["result"]["content"][0]["text"])
            self.assertTrue(body["ok"])
            self.assertTrue(body["post_snapshot_skipped"])
            snaps_before_macro = backend.snapshot_calls

            res_m = srv.handle_jsonrpc(
                {
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {
                        "name": "desktop_act",
                        "arguments": {
                            "window_id": "w_note",
                            "steps": [
                                {"ref": "@e1", "action": "press"},
                                {"ref": "@e1", "action": "press"},
                                {"ref": "@e1", "action": "press"},
                            ],
                        },
                    },
                }
            )
            m_body = json.loads(res_m["result"]["content"][0]["text"])
            self.assertTrue(m_body["ok"])
            self.assertEqual(m_body["completed_steps"], 3)
            self.assertIn("ui_diff", m_body["last"])
            self.assertLess(backend.snapshot_calls - snaps_before_macro, 6)

    def test_02_real_noca_quirk_mitigations_type_interval_and_screenshot_fallback(
        self,
    ) -> None:
        recorded_type_payloads: list[dict[str, Any]] = []
        png_b64 = base64.b64encode(b"\x89PNG\r\n\x1a\nfallback").decode("ascii")

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                return

            def do_GET(self) -> None:
                if "root_id=root_neg" in self.path:
                    self.send_response(500)
                    self.end_headers()
                    return
                if self.path.startswith("/screenshot/"):
                    payload = {
                        "ok": True,
                        "data": {
                            "state": {
                                "header": {"state_id": "state_fb_1"},
                                "image": {"disposition": "inline", "base64": png_b64},
                                "geometry": {},
                            }
                        },
                    }
                    raw = json.dumps(payload).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                    return
                self.send_response(404)
                self.end_headers()

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                if self.path == "/keyboard/type":
                    recorded_type_payloads.append(body)
                resp = json.dumps(
                    {"ok": True, "data": {"execution": {"status": "dispatched"}}}
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(resp)))
                self.end_headers()
                self.wfile.write(resp)

        httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        port = httpd.server_address[1]
        t = Thread(target=httpd.serve_forever, daemon=True)
        t.start()
        try:
            host = "127.0.0.1"
            cfg = ConfigManager(
                cli_overrides={"backends": {"noca_url": f"http://{host}:{port}"}}
            )
            backend = NocaStandaloneBackend(lambda: cfg.current)
            backend._real_protocol = True

            img_bytes, sid = backend.screenshot("root_neg")
            self.assertTrue(img_bytes.startswith(b"\x89PNG"))
            self.assertEqual(sid, "state_fb_1")

            res = backend.keyboard_action(
                state_id="state_fb_1", text="Hello World! 123"
            )
            self.assertTrue(res.ok)
            self.assertEqual(len(recorded_type_payloads), 1)
            self.assertGreaterEqual(recorded_type_payloads[0].get("interval_ms", 0), 15)
        finally:
            httpd.shutdown()
            httpd.server_close()

    def test_03_unified_browser_and_terminal_tools_with_dlp_and_wal(self) -> None:
        class SiblingHandler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                return

            def do_GET(self) -> None:
                raw = json.dumps(
                    {
                        "ok": True,
                        "ready": True,
                        "tabs": [{"id": "t1", "url": "about:blank"}],
                    }
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                _ = self.rfile.read(length)
                if self.path == "/terminal/exec":
                    out = {
                        "ok": True,
                        "stdout": "key=sk-1234567890abcdefghijklmnop done",
                        "exit_code": 0,
                    }
                else:
                    out = {"ok": True, "result": "navigated"}
                raw = json.dumps(out).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        httpd = ThreadingHTTPServer(("127.0.0.1", 0), SiblingHandler)
        port = httpd.server_address[1]
        t = Thread(target=httpd.serve_forever, daemon=True)
        t.start()
        try:
            with tempfile.TemporaryDirectory() as td:
                host = "127.0.0.1"
                cfg = ConfigManager(
                    cli_overrides={
                        "backends": {
                            "noca_browser_url": f"http://{host}:{port}",
                            "noca_terminal_url": f"http://{host}:{port}",
                        }
                    }
                )
                srv = NocaMcpServer(
                    cfg,
                    backend=_CountingMockBackend(),
                    lease_file=str(Path(td) / "lease.json"),
                )

                tools = srv.handle_jsonrpc(
                    {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
                )["result"]["tools"]
                tool_names = {t_def["name"] for t_def in tools}
                self.assertIn("browser_bridge", tool_names)
                self.assertIn("terminal_exec", tool_names)

                b_res = srv.handle_jsonrpc(
                    {
                        "jsonrpc": "2.0",
                        "id": 2,
                        "method": "tools/call",
                        "params": {
                            "name": "browser_bridge",
                            "arguments": {"op": "tabs"},
                        },
                    }
                )
                b_body = json.loads(b_res["result"]["content"][0]["text"])
                self.assertTrue(b_body["ok"])
                self.assertEqual(b_body["tabs"][0]["id"], "t1")

                t_gate = srv.handle_jsonrpc(
                    {
                        "jsonrpc": "2.0",
                        "id": 3,
                        "method": "tools/call",
                        "params": {
                            "name": "terminal_exec",
                            "arguments": {"op": "run", "command": "rm -rf delete_me"},
                        },
                    }
                )
                t_gate_body = json.loads(t_gate["result"]["content"][0]["text"])
                self.assertFalse(t_gate_body["ok"])
                self.assertEqual(
                    t_gate_body["error"], "HIGH_RISK_CONFIRMATION_REQUIRED"
                )

                t_run = srv.handle_jsonrpc(
                    {
                        "jsonrpc": "2.0",
                        "id": 4,
                        "method": "tools/call",
                        "params": {
                            "name": "terminal_exec",
                            "arguments": {"op": "run", "command": "echo hi"},
                        },
                    }
                )
                t_body = json.loads(t_run["result"]["content"][0]["text"])
                self.assertTrue(t_body["ok"])
                self.assertNotIn("sk-1234567890abcdefghijklmnop", t_body["stdout"])
                self.assertIn("OPENAI_KEY", t_body["redacted_secret_types"])
                wal_states = [r["state"] for r in srv.commit_wal.recent(10)]
                self.assertIn("PENDING", wal_states)
                self.assertIn("COMMITTED", wal_states)
                self.assertTrue(srv.security.audit_log.verify_chain())
        finally:
            httpd.shutdown()
            httpd.server_close()

    def test_04_gemini_neon_profile_harnesses_and_setup_dry_run(self) -> None:
        self.assertIn("gemini-neon", PROFILES)
        cfg = ConfigManager(profile="gemini-neon").current
        self.assertEqual(cfg.perception.screenshot_max_edge_px, 1536)
        self.assertTrue(cfg.execution.skip_post_snapshot_in_macros)

        with tempfile.TemporaryDirectory() as td:
            for h in ("opencode", "claude-code", "cline", "roo"):
                p = Path(td) / f"{h}.json"
                res = attach_to_harness(harness=h, profile="gemini-neon", config_path=p)
                self.assertTrue(res["ok"])
                self.assertTrue(p.exists())
            setup_res = run_setup(
                profile="gemini-neon",
                config_dest=str(Path(td) / "noca-mcp.toml"),
                harness="none",
                dry_run=True,
            )
            self.assertTrue(setup_res["ok"])
            self.assertTrue(setup_res["dry_run"])

            wal = CommitWal(state_dir=Path(td) / "wal")
            tx = wal.begin(
                tool="desktop_act", target="notepad.exe", summary="delete:item"
            )
            wal.finish(tx, ok=True, detail="executed")
            self.assertEqual(len(wal.recent(5)), 2)

    def test_05_keepalive_pool_and_atomic_batch_transaction(self) -> None:
        from noca_desktop_mcp.transport import KeepAliveHttpPool

        batch_calls: list[dict[str, Any]] = []

        class BatchHandler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:
                return

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                batch_calls.append(body)
                raw = json.dumps(
                    {
                        "ok": True,
                        "data": {
                            "execution": {"status": "dispatched"},
                            "final_successor_state_id": "state_batch_after",
                        },
                    }
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        httpd = ThreadingHTTPServer(("127.0.0.1", 0), BatchHandler)
        port = httpd.server_address[1]
        t = Thread(target=httpd.serve_forever, daemon=True)
        t.start()
        pool = KeepAliveHttpPool(max_idle_per_origin=4)
        try:
            host = "127.0.0.1"
            base = f"http://{host}:{port}"
            # Verify KeepAliveHttpPool executes back-to-back requests over keep-alive
            r1 = pool.request(
                base_url=base, method="POST", path="/actions", payload={"actions": []}
            )
            r2 = pool.request(
                base_url=base, method="POST", path="/actions", payload={"actions": []}
            )
            self.assertTrue(r1.ok and r2.ok)

            # Verify NocaStandaloneBackend.semantic_action_batch dispatches N steps in 1 HTTP call
            cfg = ConfigManager(cli_overrides={"backends": {"noca_url": base}})
            backend = NocaStandaloneBackend(lambda: cfg.current)
            backend._real_protocol = True
            batch_calls.clear()
            res = backend.semantic_action_batch(
                window_id="w_note",
                state_id="state_1",
                actions=[
                    {"ref": "@e1", "action": "press"},
                    {"ref": "@e2", "action": "set_text", "text": "hello"},
                    {"ref": "@e3", "action": "press"},
                ],
            )
            self.assertTrue(res.ok)
            self.assertEqual(len(batch_calls), 1)
            self.assertEqual(len(batch_calls[0]["actions"]), 3)
        finally:
            pool.close_all()
            httpd.shutdown()
            httpd.server_close()


if __name__ == "__main__":
    unittest.main()
