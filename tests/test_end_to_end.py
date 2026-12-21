"""End-to-end integration and chaos test suite for noca-desktop-mcp (runs with unittest or pytest)."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

from noca_desktop_mcp.config import ConfigManager
from noca_desktop_mcp.server import NocaMcpServer
from tests.mock_noca_server import start_mock_noca_server


def _call_tool(server: NocaMcpServer, name: str, arguments: dict) -> dict:
    resp = server.handle_jsonrpc(
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": arguments}}
    )
    assert resp is not None
    return resp["result"]


def _parse_text(result: dict) -> dict:
    return json.loads(result["content"][0]["text"])


class TestNocaDesktopMcpEndToEnd(unittest.TestCase):
    def setUp(self) -> None:
        self.httpd, self.url, self.mock_state = start_mock_noca_server()
        os.environ["NOCA_SERVICE_TOKEN"] = self.mock_state.token
        self.tmpdir = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self.tmpdir.name)
        cfg_mgr = ConfigManager(
            profile="deepseek-vision",
            cli_overrides={"backends": {"noca_url": self.url}},
        )
        self.server = NocaMcpServer(
            cfg_mgr,
            recipe_dir=str(self.tmp_path / "recipes"),
            lease_file=str(self.tmp_path / "leases.json"),
        )

    def tearDown(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.tmpdir.cleanup()

    def test_mcp_handshake_and_annotations(self) -> None:
        init = self.server.handle_jsonrpc({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
        self.assertEqual(init["result"]["serverInfo"]["name"], "noca-desktop-mcp")

        tools = self.server.handle_jsonrpc({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})["result"]["tools"]
        names = {t["name"]: t for t in tools}
        expected = {
            "desktop_state",
            "desktop_act",
            "desktop_visual",
            "desktop_input",
            "desktop_workflow",
            "desktop_control",
            "desktop_doctor",
        }
        self.assertTrue(expected.issubset(set(names)))
        self.assertTrue(names["desktop_state"]["annotations"]["readOnlyHint"])
        self.assertTrue(names["desktop_input"]["annotations"]["destructiveHint"])

    def test_dlp_redaction_fencing_and_denylist(self) -> None:
        wins = _parse_text(_call_tool(self.server, "desktop_state", {}))["windows"]
        by_id = {w["window_id"]: w for w in wins}
        self.assertTrue(by_id["win-opencode"]["blocked"])
        self.assertTrue(by_id["win-1pass"]["blocked"])
        self.assertFalse(by_id["win-editor"]["blocked"])

        blocked_res = _call_tool(self.server, "desktop_state", {"window_id": "win-1pass"})
        self.assertTrue(blocked_res["isError"])
        self.assertEqual(_parse_text(blocked_res)["error"], "PROCESS_BLOCKED")

        obs = _parse_text(_call_tool(self.server, "desktop_state", {"window_id": "win-editor"}))
        self.assertTrue(obs["ok"])
        self.assertIn("OPENAI_KEY", obs["redacted_secret_types"])
        self.assertNotIn("sk-proj-", obs["ui"])
        self.assertIn("[REDACTED:OPENAI_KEY]", obs["ui"])
        self.assertNotIn("super_secret_pw", obs["ui"])
        self.assertIn("[PROTECTED]", obs["ui"])
        self.assertIn(f"<{self.server.security.fence_tag}>", obs["ui"])

        obs2 = _parse_text(_call_tool(self.server, "desktop_state", {"window_id": "win-editor"}))
        self.assertTrue(obs2["is_diff"])
        self.assertIn("[NO_UI_CHANGE]", obs2["ui"])

    def test_high_risk_gating_ttl_autorefresh_and_macros(self) -> None:
        _call_tool(self.server, "desktop_state", {"window_id": "win-editor"})

        del_res = _call_tool(self.server, "desktop_act", {"window_id": "win-editor", "box_id": 5, "action": "press"})
        self.assertTrue(del_res["isError"])
        self.assertEqual(_parse_text(del_res)["error"], "HIGH_RISK_CONFIRMATION_REQUIRED")

        self.mock_state.fail_next_with_ttl = True
        macro = _parse_text(
            _call_tool(
                self.server,
                "desktop_act",
                {
                    "window_id": "win-editor",
                    "steps": [
                        {"box_id": 1, "action": "set_text", "text": "final_v2.docx"},
                        {"box_id": 4, "action": "press"},
                    ],
                },
            )
        )
        self.assertTrue(macro["ok"])
        self.assertEqual(macro["completed_steps"], 2)
        self.assertEqual(self.mock_state.doc_title, "final_v2.docx")
        self.assertTrue(self.mock_state.saved)

    def test_parallelism_explicit_stop_and_monitor_partition(self) -> None:
        _call_tool(self.server, "desktop_state", {"window_id": "win-editor"})

        _call_tool(
            self.server,
            "desktop_control",
            {
                "op": "config_patch",
                "patch": {
                    "parallelism": {
                        "mode": "monitor_partition",
                        "stop_policy": "explicit_only",
                        "human_monitors": [0],
                        "agent_monitors": [1],
                    }
                },
            },
        )

        self.server.parallelism.record_human_input(monitor_index=0)
        res = _parse_text(_call_tool(self.server, "desktop_act", {"window_id": "win-editor", "box_id": 4, "action": "press"}))
        self.assertTrue(res["ok"])
        self.assertEqual(res["dispatch_strategy"], "focusless_semantic")

        _call_tool(self.server, "desktop_control", {"op": "explicit_stop"})
        stopped = _call_tool(self.server, "desktop_act", {"window_id": "win-editor", "box_id": 4, "action": "press"})
        self.assertTrue(stopped["isError"])
        self.assertEqual(_parse_text(stopped)["error"], "PARALLEL_BLOCKED")

        _call_tool(self.server, "desktop_control", {"op": "resume"})
        resumed = _parse_text(_call_tool(self.server, "desktop_act", {"window_id": "win-editor", "box_id": 4, "action": "press"}))
        self.assertTrue(resumed["ok"])

    def test_vision_som_and_text_only_profile(self) -> None:
        _call_tool(self.server, "desktop_state", {"window_id": "win-editor"})

        vis = _call_tool(self.server, "desktop_visual", {"window_id": "win-editor"})
        self.assertFalse(vis["isError"])
        meta = json.loads(vis["content"][0]["text"])
        self.assertLessEqual(meta["sent_size"][0], 1280)
        self.assertGreaterEqual(meta["som_boxes_drawn"], 4)
        self.assertEqual(vis["content"][1]["type"], "image")

        _call_tool(self.server, "desktop_control", {"op": "config_patch", "patch": {"perception": {"vision_enabled": False}}})
        vis_off = _call_tool(self.server, "desktop_visual", {"window_id": "win-editor"})
        self.assertTrue(vis_off["isError"])
        self.assertEqual(_parse_text(vis_off)["error"], "VISION_DISABLED")

    def test_workflows_scroll_replay_trace_and_circuit_breaker(self) -> None:
        _call_tool(self.server, "desktop_state", {"window_id": "win-editor"})

        sc = _parse_text(
            _call_tool(
                self.server,
                "desktop_workflow",
                {"op": "scroll_until", "window_id": "win-editor", "pattern": "Q4 Invoice", "max_scrolls": 5},
            )
        )
        self.assertTrue(sc["found"])
        self.assertEqual(sc["scrolls_performed"], 2)

        _call_tool(self.server, "desktop_workflow", {"op": "record_start", "window_id": "win-editor", "recipe_name": "rename_and_save"})
        _call_tool(self.server, "desktop_act", {"window_id": "win-editor", "box_id": 1, "action": "set_text", "text": "{doc_name}"})
        _call_tool(self.server, "desktop_act", {"window_id": "win-editor", "box_id": 4, "action": "press"})
        saved_rec = _parse_text(_call_tool(self.server, "desktop_workflow", {"op": "record_stop"}))
        self.assertEqual(saved_rec["steps"], 2)

        self.mock_state.saved = False
        replay = _parse_text(
            _call_tool(
                self.server,
                "desktop_workflow",
                {
                    "op": "replay",
                    "window_id": "win-editor",
                    "recipe_name": "rename_and_save",
                    "params": {"doc_name": "replayed.docx"},
                },
            )
        )
        self.assertTrue(replay["ok"])
        self.assertEqual(replay["llm_tokens_used"], 0)
        self.assertEqual(self.mock_state.doc_title, "replayed.docx")

        trace_path = self.tmp_path / "trace.html"
        tr = _parse_text(_call_tool(self.server, "desktop_workflow", {"op": "export_trace", "output_path": str(trace_path)}))
        self.assertTrue(tr["ok"])
        self.assertTrue(tr["chain_valid"])
        self.assertTrue(trace_path.exists())

        self.mock_state.noop_mode = True
        self.server.parallelism.reset_circuit_breaker()
        cb_tripped = False
        for _ in range(5):
            r = _parse_text(_call_tool(self.server, "desktop_act", {"window_id": "win-editor", "box_id": 4, "action": "press"}))
            if "circuit_breaker" in r:
                cb_tripped = True
                break
        self.assertTrue(cb_tripped)

    def test_doctor(self) -> None:
        doc = _parse_text(_call_tool(self.server, "desktop_doctor", {}))
        checks = {c["check"]: c["ok"] for c in doc["checks"]}
        self.assertTrue(checks["python_version"])
        self.assertTrue(checks["noca_controller_health"])


if __name__ == "__main__":
    unittest.main()
