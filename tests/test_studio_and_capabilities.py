"""Tests for modular Desktop/Browser/CLI capability toggles and Visual Customizer Studio."""

from __future__ import annotations

import json
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from noca_desktop_mcp.config import ConfigManager
from noca_desktop_mcp.server import NocaMcpServer
from noca_desktop_mcp.studio import compute_change_impacts, create_studio_server

try:
    from tests.mock_noca_server import start_mock_noca_server
except ImportError:
    from mock_noca_server import start_mock_noca_server  # type: ignore


class TestStudioAndCapabilityToggles(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.mock_srv, cls.mock_url, _ = start_mock_noca_server()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.mock_srv.shutdown()
        cls.mock_srv.server_close()

    def test_01_capability_toggles_filter_tools_and_block_disabled_calls(self) -> None:
        cm = ConfigManager(
            cli_overrides={
                "backends": {"noca_url": self.mock_url},
                "capabilities": {
                    "desktop_enabled": True,
                    "browser_enabled": False,
                    "terminal_enabled": False,
                },
            }
        )
        srv = NocaMcpServer(cm)
        tools_res = srv.handle_jsonrpc(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
        )
        names = {t["name"] for t in tools_res["result"]["tools"]}
        self.assertIn("desktop_state", names)
        self.assertNotIn("browser_bridge", names)
        self.assertNotIn("terminal_exec", names)
        self.assertEqual(len(names), 7)

        call_res = srv.handle_jsonrpc(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "terminal_exec", "arguments": {"op": "run", "command": "echo hi"}},
            }
        )
        self.assertTrue(call_res["result"]["isError"])
        payload = json.loads(call_res["result"]["content"][0]["text"])
        self.assertEqual(payload["error"], "CAPABILITY_DISABLED")
        self.assertEqual(payload["capability"], "terminal")

        cm.update_runtime(
            {"capabilities": {"desktop_enabled": False, "terminal_enabled": True}}
        )
        tools_res2 = srv.handle_jsonrpc(
            {"jsonrpc": "2.0", "id": 3, "method": "tools/list", "params": {}}
        )
        names2 = {t["name"] for t in tools_res2["result"]["tools"]}
        self.assertNotIn("desktop_state", names2)
        self.assertNotIn("desktop_act", names2)
        self.assertIn("terminal_exec", names2)
        self.assertEqual(len(names2), 3)

    def test_02_studio_ui_csrf_impact_preview_save_and_hot_reload(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_file = Path(tmp) / "noca-mcp.toml"
            cfg_file.write_text(
                f'[backends]\nnoca_url = "{self.mock_url}"\n', encoding="utf-8"
            )
            httpd, url, csrf = create_studio_server(
                config_path=cfg_file, host="127.0.0.1", port=0
            )
            t = threading.Thread(target=httpd.serve_forever, daemon=True)
            t.start()
            try:
                with urllib.request.urlopen(url + "/") as r:
                    self.assertEqual(r.status, 200)
                    self.assertIn("noca-desktop-mcp Studio", r.read().decode("utf-8"))

                with urllib.request.urlopen(url + "/api/state") as r:
                    st = json.loads(r.read().decode("utf-8"))
                    self.assertTrue(st["ok"])
                    self.assertEqual(len(st["active_tools"]), 9)

                bad_req = urllib.request.Request(
                    url + "/api/preview",
                    data=b"{}",
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(bad_req)
                self.assertEqual(ctx.exception.code, 403)

                draft = st["config"]
                draft["capabilities"]["terminal_enabled"] = False
                draft["security"]["dlp_secret_redaction"] = False
                prev_req = urllib.request.Request(
                    url + "/api/preview",
                    data=json.dumps(draft).encode("utf-8"),
                    headers={"Content-Type": "application/json", "X-Studio-Token": csrf},
                    method="POST",
                )
                with urllib.request.urlopen(prev_req) as r:
                    prev = json.loads(r.read().decode("utf-8"))
                    self.assertTrue(prev["ok"])
                    self.assertNotIn("terminal_exec", prev["active_tools"])
                    impact_settings = {i["setting"] for i in prev["impacts"]}
                    self.assertIn("capabilities.terminal_enabled", impact_settings)
                    self.assertIn("security.dlp_secret_redaction", impact_settings)
                    self.assertIn("terminal_enabled = false", prev["toml"])

                srv = NocaMcpServer(ConfigManager(config_path=cfg_file))
                self.assertEqual(
                    len(srv.handle_jsonrpc({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}})["result"]["tools"]),
                    9,
                )
                time.sleep(0.02)
                save_req = urllib.request.Request(
                    url + "/api/save",
                    data=json.dumps(draft).encode("utf-8"),
                    headers={"Content-Type": "application/json", "X-Studio-Token": csrf},
                    method="POST",
                )
                with urllib.request.urlopen(save_req) as r:
                    saved = json.loads(r.read().decode("utf-8"))
                    self.assertTrue(saved["ok"])
                    self.assertIsNotNone(saved["backup_path"])

                reloaded_tools = srv.handle_jsonrpc(
                    {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}
                )["result"]["tools"]
                self.assertEqual(len(reloaded_tools), 8)
                self.assertNotIn("terminal_exec", {x["name"] for x in reloaded_tools})
            finally:
                httpd.shutdown()
                httpd.server_close()

    def test_03_non_loopback_studio_bind_rejected(self) -> None:
        with self.assertRaises(ValueError):
            create_studio_server(host="0.0.0.0", port=0)

    def test_04_impact_notices_cover_all_capability_toggles(self) -> None:
        cur = {"capabilities": {"desktop_enabled": True, "browser_enabled": True, "terminal_enabled": True}}
        nxt = {"capabilities": {"desktop_enabled": False, "browser_enabled": False, "terminal_enabled": False}}
        impacts = compute_change_impacts(cur, nxt)
        self.assertEqual(len(impacts), 3)
        for it in impacts:
            self.assertIn("CAPABILITY_DISABLED", it["detail"])


if __name__ == "__main__":
    unittest.main()
