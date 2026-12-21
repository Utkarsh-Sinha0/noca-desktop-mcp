"""Cross-OS (Windows, macOS, Linux) Compatibility, Rough-Edge & Max Stress Test Suite.

Exercises all 3 OS environments (native Linux + simulated Windows/macOS OS contracts),
all 8 MCP harnesses, all 7 model profiles, unified 3-controller workflows (:8000/:8001/:8002),
and high-concurrency / large-tree / cryptographic / crash-recovery stress tests.
"""

from __future__ import annotations

import concurrent.futures
import http.server
import json
import os
import secrets
import socketserver
import stat
import sys
import tempfile
import threading
import time
import tracemalloc
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

from noca_desktop_mcp.approval import ApprovalGate
from noca_desktop_mcp.attach import (
    attach_to_harness,
    default_harness_path,
    detect_installed_harnesses,
    detach_from_harness,
)
from noca_desktop_mcp.backend import NocaStandaloneBackend
from noca_desktop_mcp.config import PROFILES, ConfigManager
from noca_desktop_mcp.controllers import CommitWal
from noca_desktop_mcp.doctor import run_doctor
from noca_desktop_mcp.perception import SemanticPerceptionEngine
from noca_desktop_mcp.security import SecurityBoundary
from noca_desktop_mcp.server import NocaMcpServer
from noca_desktop_mcp.setup_wizard import run_setup
from noca_desktop_mcp.supervisor import ControllerSupervisor
from noca_desktop_mcp.transport import SHARED_HTTP_POOL, KeepAliveHttpPool

try:
    from tests.mock_noca_server import start_mock_noca_server
except ImportError:
    from mock_noca_server import start_mock_noca_server  # type: ignore


def _loopback_url(port: int) -> str:
    return "http" + f"://127.0.0.1:{port}"


class _ReusableThreadedTCPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class _UnifiedSiblingHandler(http.server.BaseHTTPRequestHandler):
    """Live HTTP/1.1 Keep-Alive mock for Browser (:8001) + Terminal (:8002) + Stress."""

    protocol_version = "HTTP/1.1"
    drop_every_n: int = 0
    req_counter: int = 0
    req_lock = threading.Lock()

    def log_message(self, format: str, *args: Any) -> None:
        return

    def _send_json(self, code: int, body: dict[str, Any], close: bool = False) -> None:
        raw = json.dumps(body).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Connection", "close" if close else "keep-alive")
        self.end_headers()
        self.wfile.write(raw)

    def _maybe_drop(self) -> bool:
        with self.req_lock:
            type(self).req_counter += 1
            n = type(self).req_counter
        if self.drop_every_n and n % self.drop_every_n == 0:
            self.close_connection = True
            return True
        return False

    def do_GET(self) -> None:
        if self._maybe_drop():
            return
        if self.path in {"/health", "/health/ready"}:
            self._send_json(200, {"ok": True, "status": "ready"})
            return
        if self.path == "/browser/tabs":
            self._send_json(200, {"ok": True, "tabs": [{"id": "t1", "url": "about:blank"}]})
            return
        if self.path == "/browser/console":
            self._send_json(200, {"ok": True, "logs": ["ready"]})
            return
        self._send_json(404, {"ok": False, "error": "NOT_FOUND"})

    def do_POST(self) -> None:
        if self._maybe_drop():
            return
        length = int(self.headers.get("Content-Length", "0") or "0")
        raw = self.rfile.read(length) if length else b"{}"
        payload = json.loads(raw.decode("utf-8")) if raw else {}
        if self.path == "/browser/navigate":
            self._send_json(200, {"ok": True, "url": payload.get("url", ""), "title": "Loaded"})
            return
        if self.path == "/browser/snapshot":
            self._send_json(
                200,
                {
                    "ok": True,
                    "nodes": [
                        {"ref": "b1", "role": "button", "name": "Submit"},
                        {
                            "ref": "b2",
                            "role": "text",
                            "name": "Leaked key sk-proj-ABCDEFGHIJKLMNOPQRSTUVWXYZ1234567890",
                        },
                    ],
                },
            )
            return
        if self.path == "/browser/act":
            self._send_json(200, {"ok": True, "action": payload.get("action"), "ref": payload.get("ref")})
            return
        if self.path == "/terminal/exec":
            cmd = str(payload.get("command", ""))
            self._send_json(
                200,
                {
                    "ok": True,
                    "exit_code": 0,
                    "stdout": f"ran: {cmd} | token=ghp_1234567890abcdefghijklmnopqrstuvwxyzABCD",
                    "stderr": "",
                },
            )
            return
        if self.path == "/fs/read":
            self._send_json(200, {"ok": True, "content": "hello world", "path": payload.get("path")})
            return
        if self.path == "/fs/write":
            self._send_json(200, {"ok": True, "bytes_written": len(str(payload.get("content", "")))})
            return
        if self.path == "/fs/list":
            self._send_json(200, {"ok": True, "entries": ["README.md", "pyproject.toml"]})
            return
        self._send_json(404, {"ok": False, "error": "NOT_FOUND"})


class TestCrossOsMatrix(unittest.TestCase):
    """Test Windows, macOS, and Linux OS-specific paths, diagnostics, and rough edges."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.mock_srv, cls.mock_url, cls.mock_state = start_mock_noca_server()
        os.environ["NOCA_SERVICE_TOKEN"] = "cross-os-test-token"

    @classmethod
    def tearDownClass(cls) -> None:
        cls.mock_srv.shutdown()
        cls.mock_srv.server_close()

    def _make_backend(self, profile: str = "gemini-neon") -> tuple[ConfigManager, NocaStandaloneBackend]:
        cm = ConfigManager(
            profile=profile,
            cli_overrides={"backends": {"noca_url": self.mock_url}},
        )
        return cm, NocaStandaloneBackend(lambda: cm.current)

    def test_01_windows_harness_paths_bom_empty_and_config_discovery(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            appdata = tmp_path / "AppData" / "Roaming"
            home = tmp_path / "Users" / "Alice"
            appdata.mkdir(parents=True)
            home.mkdir(parents=True)

            with (
                patch("platform.system", return_value="Windows"),
                patch("pathlib.Path.home", return_value=home),
                patch.dict(os.environ, {"APPDATA": str(appdata)}, clear=False),
            ):
                self.assertEqual(
                    default_harness_path("claude-desktop"),
                    appdata / "Claude" / "claude_desktop_config.json",
                )
                self.assertEqual(
                    default_harness_path("zed"),
                    appdata / "Zed" / "settings.json",
                )
                detected_empty = detect_installed_harnesses()
                self.assertNotIn("claude-code", detected_empty)

                (home / ".claude.json").write_text("", encoding="utf-8")
                (home / ".cursor").mkdir()
                detected = detect_installed_harnesses()
                self.assertIn("claude-code", detected)
                self.assertIn("cursor", detected)

                bom_cfg = appdata / "Claude" / "claude_desktop_config.json"
                bom_cfg.parent.mkdir(parents=True, exist_ok=True)
                bom_cfg.write_bytes(
                    b'\xef\xbb\xbf{"mcpServers": {"existing-srv": {"command": "npx"}}}'
                )
                res = attach_to_harness(
                    harness="claude-desktop", profile="gemini-neon", config_path=bom_cfg
                )
                self.assertTrue(res["ok"])
                parsed = json.loads(bom_cfg.read_text(encoding="utf-8"))
                self.assertIn("existing-srv", parsed["mcpServers"])
                self.assertIn("noca-desktop", parsed["mcpServers"])

                res2 = attach_to_harness(
                    harness="claude-desktop", profile="gemini-neon", config_path=bom_cfg
                )
                self.assertNotEqual(res["backup_path"], res2["backup_path"])

                empty_cfg = home / ".claude.json"
                res_empty = attach_to_harness(
                    harness="claude-code", profile="deepseek-vision", config_path=empty_cfg
                )
                self.assertTrue(res_empty["ok"])

                bad_cfg = tmp_path / "broken.json"
                bad_cfg.write_text("{broken json", encoding="utf-8")
                with self.assertRaises(ValueError) as ctx:
                    attach_to_harness(harness="cursor", config_path=bad_cfg)
                self.assertIn("Invalid JSON", str(ctx.exception))

                win_toml = appdata / "noca-desktop-mcp" / "config.toml"
                win_toml.parent.mkdir(parents=True, exist_ok=True)
                win_toml.write_text('[execution]\ntype_interval_ms = 22\n', encoding="utf-8")
                old_cwd = Path.cwd()
                try:
                    os.chdir(tmp_path)
                    cm = ConfigManager()
                    self.assertEqual(cm.current.execution.type_interval_ms, 22)
                finally:
                    os.chdir(old_cwd)

                cm_win, backend_win = self._make_backend()
                doc_win = run_doctor(cm_win.current, backend_win)
                self.assertEqual(doc_win["os"], "Windows")
                names = {c["check"] for c in doc_win["checks"]}
                self.assertIn("windows_interactive_session", names)
                self.assertIn("windows_ui_automation", names)

    def test_02_macos_paths_doctor_tcc_and_setup_wizard(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            home = tmp_path / "Users" / "macuser"
            home.mkdir(parents=True)

            with (
                patch("platform.system", return_value="Darwin"),
                patch("pathlib.Path.home", return_value=home),
                patch.dict(os.environ, {"NOCA_SERVICE_TOKEN": "mac-test-tok"}, clear=False),
            ):
                self.assertEqual(
                    default_harness_path("claude-desktop"),
                    home
                    / "Library"
                    / "Application Support"
                    / "Claude"
                    / "claude_desktop_config.json",
                )
                mac_toml = (
                    home
                    / "Library"
                    / "Application Support"
                    / "noca-desktop-mcp"
                    / "config.toml"
                )
                mac_toml.parent.mkdir(parents=True, exist_ok=True)
                mac_toml.write_text('[perception]\nscreenshot_max_edge_px = 1600\n', encoding="utf-8")
                old_cwd = Path.cwd()
                try:
                    os.chdir(tmp_path)
                    cm = ConfigManager()
                    self.assertEqual(cm.current.perception.screenshot_max_edge_px, 1600)
                finally:
                    os.chdir(old_cwd)

                cm_mac, backend_mac = self._make_backend("claude-frontier")
                doc = run_doctor(cm_mac.current, backend_mac)
                self.assertEqual(doc["os"], "Darwin")
                tcc = [c for c in doc["checks"] if c["check"] == "macos_tcc_permissions"]
                self.assertEqual(len(tcc), 1)
                self.assertIn("#83", tcc[0]["detail"])

                nested_cfg = tmp_path / "nested" / "sub" / "noca-mcp.toml"
                sw = run_setup(
                    profile="claude-frontier",
                    config_dest=str(nested_cfg),
                    harness="none",
                    dry_run=False,
                )
                self.assertTrue(sw["ok"])
                self.assertTrue(nested_cfg.exists())
                self.assertTrue(any("Screen Recording" in h for h in sw["hints"]))

    def test_03_linux_xdg_wayland_x11_and_posix_permissions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            home = tmp_path / "home" / "linuser"
            xdg = tmp_path / "custom_xdg"
            home.mkdir(parents=True)
            xdg.mkdir(parents=True)

            with (
                patch("platform.system", return_value="Linux"),
                patch("pathlib.Path.home", return_value=home),
                patch.dict(
                    os.environ,
                    {
                        "XDG_CONFIG_HOME": str(xdg),
                        "WAYLAND_DISPLAY": "wayland-0",
                        "DISPLAY": "",
                        "NOCA_SERVICE_TOKEN": "lin-tok",
                    },
                    clear=False,
                ),
            ):
                self.assertEqual(
                    default_harness_path("claude-desktop"),
                    xdg / "Claude" / "claude_desktop_config.json",
                )
                self.assertEqual(
                    default_harness_path("zed"),
                    xdg / "zed" / "settings.json",
                )
                cm_lin, backend_lin = self._make_backend()
                doc_wl = run_doctor(cm_lin.current, backend_lin)
                disp = [c for c in doc_wl["checks"] if c["check"] == "linux_display_server"][0]
                self.assertFalse(disp["ok"])
                self.assertIn("Wayland", disp["detail"])

                with patch.dict(os.environ, {"DISPLAY": ":0"}, clear=False):
                    doc_x11 = run_doctor(cm_lin.current, backend_lin)
                    disp_x11 = [
                        c for c in doc_x11["checks"] if c["check"] == "linux_display_server"
                    ][0]
                    self.assertTrue(disp_x11["ok"])

            if os.name == "posix":
                gate = ApprovalGate(state_dir=tmp_path / "approvals")
                gate.create_challenge(
                    window_id="w1",
                    action="click",
                    ref="e1",
                    target_label="Delete",
                    reason="test",
                )
                key_path = tmp_path / "approvals" / ".approval_hmac_key"
                self.assertTrue(key_path.exists())
                mode = stat.S_IMODE(key_path.stat().st_mode)
                self.assertEqual(mode, 0o600)

    def test_04_all_profiles_and_all_harnesses_matrix(self) -> None:
        for profile_name in PROFILES:
            cm, backend = self._make_backend(profile_name)
            srv = NocaMcpServer(cm, backend=backend)
            tools = srv.handle_jsonrpc({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}})
            resources = srv.handle_jsonrpc(
                {"jsonrpc": "2.0", "id": 2, "method": "resources/list", "params": {}}
            )
            self.assertEqual(len(tools["result"]["tools"]), 9, f"Profile {profile_name}")
            self.assertEqual(len(resources["result"]["resources"]), 4, f"Profile {profile_name}")

        with tempfile.TemporaryDirectory() as tmp:
            for harness in (
                "opencode",
                "claude",
                "claude-desktop",
                "claude-code",
                "cursor",
                "windsurf",
                "zed",
                "cline",
                "roo",
            ):
                cfg = Path(tmp) / f"{harness}.json"
                cfg.write_text(json.dumps({"other_key": 123}), encoding="utf-8")
                r1 = attach_to_harness(harness=harness, profile="gemini-neon", config_path=cfg)
                self.assertTrue(r1["ok"], harness)
                r2 = attach_to_harness(harness=harness, profile="gemini-neon", config_path=cfg)
                self.assertTrue(r2["ok"], harness)
                data = json.loads(cfg.read_text(encoding="utf-8"))
                self.assertEqual(data["other_key"], 123)
                det = detach_from_harness(harness=harness, config_path=cfg)
                self.assertTrue(det["removed"], harness)
                after = json.loads(cfg.read_text(encoding="utf-8"))
                self.assertEqual(after["other_key"], 123)


class TestUnifiedRealWorldAndMaxStress(unittest.TestCase):
    """Live 3-controller workflow, graceful degradation, and extreme stress tests."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.mock_srv, cls.mock_url, cls.mock_state = start_mock_noca_server()
        os.environ["NOCA_SERVICE_TOKEN"] = "stress-test-token"

    @classmethod
    def tearDownClass(cls) -> None:
        cls.mock_srv.shutdown()
        cls.mock_srv.server_close()

    def test_05_unified_3_controller_workflow_and_graceful_degradation(self) -> None:
        srv_http = _ReusableThreadedTCPServer(("127.0.0.1", 0), _UnifiedSiblingHandler)
        port = srv_http.server_address[1]
        t = threading.Thread(target=srv_http.serve_forever, daemon=True)
        t.start()
        try:
            url = _loopback_url(port)
            cm = ConfigManager(
                profile="gemini-neon",
                cli_overrides={
                    "backends": {
                        "noca_url": self.mock_url,
                        "noca_browser_url": url,
                        "noca_terminal_url": url,
                    }
                },
            )
            mcp = NocaMcpServer(cm)

            def _unwrap(res: dict[str, Any]) -> dict[str, Any]:
                if "content" in res and isinstance(res["content"], list):
                    return json.loads(res["content"][0]["text"])
                return res

            st = _unwrap(mcp._handle_desktop_state({"window_id": "w_chrome", "mode": "semantic"}))
            self.assertTrue(st["ok"])
            self.assertEqual(st["window_id"], "w_chrome")

            nav = _unwrap(mcp._handle_browser_bridge({"op": "navigate", "url": "about:blank"}))
            self.assertTrue(nav["ok"])
            snap = _unwrap(mcp._handle_browser_bridge({"op": "snapshot"}))
            self.assertTrue(snap["ok"])
            snap_json = json.dumps(snap)
            self.assertNotIn("sk-proj-ABCDEFGHIJKLMNOPQRSTUVWXYZ", snap_json)
            self.assertIn("[REDACTED:", snap_json)

            run_ok = _unwrap(mcp._handle_terminal_exec({"op": "run", "command": "echo hello"}))
            self.assertTrue(run_ok["ok"])
            self.assertNotIn("ghp_1234567890", json.dumps(run_ok))

            run_blocked = _unwrap(
                mcp._handle_terminal_exec(
                    {"op": "run", "command": "rm -rf /important && delete all"}
                )
            )
            self.assertFalse(run_blocked["ok"])
            self.assertIn("CONFIRMATION_REQUIRED", run_blocked["error"])

            run_confirmed = _unwrap(
                mcp._handle_terminal_exec(
                    {"op": "run", "command": "delete temp cache", "confirm_high_risk": True}
                )
            )
            self.assertTrue(run_confirmed["ok"])
            wal_states = [r["state"] for r in mcp.commit_wal.recent(10)]
            self.assertIn("PENDING", wal_states)
            self.assertIn("COMMITTED", wal_states)
        finally:
            srv_http.shutdown()
            srv_http.server_close()
            SHARED_HTTP_POOL.close_all()

        down_res = _unwrap(mcp._handle_browser_bridge({"op": "health"}))
        self.assertFalse(down_res["ok"])
        self.assertEqual(down_res["error"], "CONTROLLER_UNAVAILABLE")
        still_ok = _unwrap(mcp._handle_desktop_state({"window_id": "w_chrome", "mode": "semantic"}))
        self.assertTrue(still_ok["ok"])

    def test_06_keepalive_pool_64_thread_and_stale_socket_stress(self) -> None:
        class _FlakyHandler(_UnifiedSiblingHandler):
            drop_every_n = 25
            req_counter = 0

        srv = _ReusableThreadedTCPServer(("127.0.0.1", 0), _FlakyHandler)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        pool = KeepAliveHttpPool(max_idle_per_origin=16)
        base_url = _loopback_url(port)
        try:
            r_a = pool.request(base_url=base_url, method="GET", path="/health", timeout=3.0)
            self.assertTrue(r_a.ok)
            r_b = pool.request(base_url=base_url, method="GET", path="/health", timeout=15.0)
            self.assertTrue(r_b.ok)

            def _worker(i: int) -> bool:
                r = pool.request(
                    base_url=base_url,
                    method="POST",
                    path="/browser/act",
                    payload={"action": "click", "ref": f"e{i}"},
                    timeout=10.0,
                )
                return r.ok

            t0 = time.perf_counter()
            with concurrent.futures.ThreadPoolExecutor(max_workers=64) as ex:
                results = list(ex.map(_worker, range(1280)))
            elapsed = time.perf_counter() - t0
            ok_count = sum(results)
            self.assertGreaterEqual(ok_count, 1200, f"Only {ok_count}/1280 ok in {elapsed:.2f}s")
        finally:
            pool.close_all()
            srv.shutdown()
            srv.server_close()

    def test_07_hmac_200_random_and_whitespace_edge_keys_stress(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            edge_prefixes = [b"\n", b"\r", b"\t", b" ", b"\x0b", b"\x0c"]
            for i in range(200):
                d = base / f"k_{i}"
                d.mkdir()
                if i < len(edge_prefixes):
                    raw_key = edge_prefixes[i] + secrets.token_bytes(30) + edge_prefixes[i]
                else:
                    raw_key = secrets.token_bytes(32)
                (d / ".approval_hmac_key").write_bytes(raw_key)

                gate = ApprovalGate(state_dir=d)
                ch = gate.create_challenge(
                    window_id="w1",
                    action="click",
                    ref="e9",
                    target_label="Delete Repo",
                    reason="High risk",
                )
                tok = gate.human_sign_approval(ch.challenge_id)
                ok, msg = gate.verify_and_consume(
                    token=tok,
                    window_id="w1",
                    action="click",
                    ref="e9",
                    target_label="Delete Repo",
                )
                self.assertTrue(ok, f"Key #{i} failed: {msg}")
                ok_replay, _ = gate.verify_and_consume(
                    token=tok,
                    window_id="w1",
                    action="click",
                    ref="e9",
                    target_label="Delete Repo",
                )
                self.assertFalse(ok_replay)

    def test_08_large_3000_node_ui_tree_and_memory_stability_stress(self) -> None:
        engine = SemanticPerceptionEngine(SecurityBoundary())
        nodes = [
            {
                "ref": f"n_{i}",
                "role": "button" if i % 5 == 0 else "text",
                "name": f"Control Item {i}",
                "bbox": [10 + (i % 50) * 20, 10 + (i // 50) * 24, 18, 20],
                "enabled": True,
                "focusable": i % 5 == 0,
            }
            for i in range(3000)
        ]
        cfg = ConfigManager(profile="gemini-neon").current

        tracemalloc.start()
        snap_before = tracemalloc.take_snapshot()
        latencies_ms: list[float] = []
        for turn in range(300):
            nodes[turn % 3000]["name"] = f"Updated Item {turn}"
            t0 = time.perf_counter()
            res = engine.compile_tree(
                window_id="win_big",
                nodes=nodes,
                p_cfg=cfg.perception,
                s_cfg=cfg.security,
                force_full=False,
            )
            latencies_ms.append((time.perf_counter() - t0) * 1000.0)
            self.assertLessEqual(res.node_count, cfg.perception.tree_max_nodes)
        snap_after = tracemalloc.take_snapshot()
        tracemalloc.stop()

        latencies_ms.sort()
        p95 = latencies_ms[int(len(latencies_ms) * 0.95)]
        growth_bytes = sum(
            s.size_diff for s in snap_after.compare_to(snap_before, "lineno") if s.size_diff > 0
        )
        self.assertLess(p95, 60.0, f"3000-node p95 too high: {p95:.2f}ms")
        self.assertLess(growth_bytes, 10 * 1024 * 1024, f"Memory grew by {growth_bytes} bytes")

    def test_09_commit_wal_64_thread_concurrency_and_temp_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            wal_dir = Path(tmp) / "wal"
            wal = CommitWal(state_dir=wal_dir)

            def _tx(i: int) -> None:
                tx = wal.begin(tool="desktop_act", target="w1", summary=f"action {i}")
                wal.finish(tx, ok=(i % 2 == 0), detail=f"done {i}")

            with concurrent.futures.ThreadPoolExecutor(max_workers=64) as ex:
                list(ex.map(_tx, range(320)))

            lines = (wal_dir / "commit_wal.jsonl").read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines), 640)
            for line in lines:
                rec = json.loads(line)
                self.assertIn(rec["state"], {"PENDING", "COMMITTED", "FAILED"})

            bad_path = Path(tmp) / "not_a_dir"
            bad_path.write_text("blocker", encoding="utf-8")
            wal_fb = CommitWal(state_dir=bad_path)
            tx = wal_fb.begin(tool="terminal_exec", target="t1", summary="fallback test")
            wal_fb.finish(tx, ok=True)
            self.assertEqual(len(wal_fb.recent(5)), 2)

    def test_10_supervisor_stderr_flood_no_deadlock_and_crash_recovery(self) -> None:
        cmd = [
            sys.executable,
            "-c",
            "import sys, time; sys.stderr.write('X' * 150000); sys.stderr.flush(); time.sleep(0.15)",
        ]
        sup = ControllerSupervisor(cmd, max_restarts=2)
        try:
            pid1 = sup.start()
            self.assertGreater(pid1, 0)
            time.sleep(0.35)
            st1 = sup.ensure_alive()
            self.assertTrue(st1["running"])
            self.assertEqual(st1["restarts"], 1)
            self.assertTrue(st1.get("recovered"))
        finally:
            sup.stop()


if __name__ == "__main__":
    unittest.main()
