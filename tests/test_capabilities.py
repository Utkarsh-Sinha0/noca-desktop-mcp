"""Core Capabilities Verification Suite:
1. Real stdio subprocess E2E JSON-RPC framing & clean EOF exit
2. Multi-target fleet routing across two live NOCA controllers
3. Fuzzy semantic element matching & self-healing zero-token recipe replay
4. Quadrant/region zoom & unchanged-frame SHA-256 deduplication (0 image bytes)
5. Stage 2 Local OCR box registration & click-by-box_id
6. Human-in-the-loop 2FA/CAPTCHA handoff_wait auto-resume
7. ControllerSupervisor auto-restart on child crash & clean stop()
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from noca_desktop_mcp.config import ConfigManager
from noca_desktop_mcp.ocr import OcrBox
from noca_desktop_mcp.server import NocaMcpServer
from noca_desktop_mcp.supervisor import ControllerSupervisor
from tests.mock_noca_server import start_mock_noca_server


class TestCapabilities(unittest.TestCase):
    def setUp(self) -> None:
        self.httpd1, self.url1, self.state1 = start_mock_noca_server()
        os.environ["NOCA_SERVICE_TOKEN"] = self.state1.token
        self.tmpdir = tempfile.TemporaryDirectory()
        self.tmp = Path(self.tmpdir.name)
        self.cfg_mgr = ConfigManager(
            profile="deepseek-vision",
            cli_overrides={
                "backends": {"noca_url": self.url1},
                "execution": {"rate_limit_actions_per_min": 5000},
            },
        )
        self.server = NocaMcpServer(
            self.cfg_mgr,
            recipe_dir=str(self.tmp / "recipes"),
            lease_file=str(self.tmp / "leases.json"),
        )

    def tearDown(self) -> None:
        self.httpd1.shutdown()
        self.httpd1.server_close()
        self.tmpdir.cleanup()

    def _call(self, tool: str, args: dict) -> dict:
        resp = self.server.handle_jsonrpc(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": args}}
        )
        return resp["result"]

    def test_01_real_stdio_subprocess_e2e(self) -> None:
        """Spawn actual `python3 -m noca_desktop_mcp serve` over stdio pipes and exchange JSON-RPC."""
        repo_root = Path(__file__).resolve().parents[1]
        env = os.environ.copy()
        env["PYTHONPATH"] = str(repo_root / "src")
        env["NOCA_SERVICE_TOKEN"] = self.state1.token

        proc = subprocess.Popen(
            [sys.executable, "-m", "noca_desktop_mcp", "serve", "--noca-url", self.url1, "--profile", "deepseek-text"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
        )
        reqs = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-11-25"}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "ping"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/list"},
        ]
        payload = "\n".join(json.dumps(r) for r in reqs) + "\n"
        stdout, stderr = proc.communicate(payload, timeout=10)
        self.assertEqual(proc.returncode, 0, f"stderr={stderr}")
        lines = [json.loads(line) for line in stdout.strip().splitlines() if line.strip()]
        self.assertEqual(len(lines), 3)  # notification yields no response
        self.assertEqual(lines[0]["id"], 1)
        self.assertEqual(lines[0]["result"]["serverInfo"]["name"], "noca-desktop-mcp")
        self.assertEqual(lines[1]["id"], 2)
        self.assertEqual(lines[2]["id"], 3)
        tool_names = [t["name"] for t in lines[2]["result"]["tools"]]
        self.assertIn("desktop_state", tool_names)
        self.assertIn("desktop_control", tool_names)

    def test_02_multi_target_fleet_routing(self) -> None:
        """Register a second live NOCA controller as target='pc2' and verify isolated execution."""
        httpd2, url2, state2 = start_mock_noca_server()
        try:
            state2.doc_title = "pc2_remote_file.docx"
            os.environ["NOCA_PC2_TOKEN"] = state2.token

            reg = json.loads(
                self._call(
                    "desktop_control",
                    {"op": "target_register", "target_id": "pc2", "noca_url": url2, "token_env": "NOCA_PC2_TOKEN"},
                )["content"][0]["text"]
            )
            self.assertTrue(reg["ok"])
            self.assertIn("pc2", reg["targets"])

            # Fetch state on default vs pc2
            s1 = json.loads(self._call("desktop_state", {"window_id": "win-editor"})["content"][0]["text"])
            s2 = json.loads(self._call("desktop_state", {"target": "pc2", "window_id": "win-editor"})["content"][0]["text"])
            self.assertIn("draft.docx", json.dumps(s1))
            self.assertIn("pc2_remote_file.docx", json.dumps(s2))

            # Act on pc2 and verify action landed ONLY on state2, not state1
            before_s1 = len(self.state1.calls)
            before_s2 = len(state2.calls)
            act2 = json.loads(
                self._call("desktop_act", {"target": "pc2", "window_id": "win-editor", "target_name": "Save", "action": "press"})[
                    "content"
                ][0]["text"]
            )
            self.assertTrue(act2["ok"], act2)
            self.assertEqual(len(self.state1.calls), before_s1)
            self.assertGreater(len(state2.calls), before_s2)
            self.assertTrue(state2.saved)
            self.assertFalse(self.state1.saved)
        finally:
            httpd2.shutdown()
            httpd2.server_close()

    def test_03_fuzzy_semantic_targeting_and_self_healing_replay(self) -> None:
        """Fuzzy target_name matches minor label shifts ('Save' -> 'Saved') and heals saved recipes at 0 LLM tokens."""
        self._call("desktop_state", {"window_id": "win-editor"})

        # Record a recipe clicking "Save" via fuzzy label "Save Draft"
        self._call("desktop_workflow", {"op": "record_start", "recipe_name": "save_doc", "window_id": "win-editor"})
        res_act = json.loads(
            self._call("desktop_act", {"window_id": "win-editor", "target_name": "Save Draft", "action": "press"})["content"][0]["text"]
        )
        self.assertTrue(res_act["ok"], res_act)
        self._call("desktop_workflow", {"op": "record_stop"})

        # Pressing Save mutated the button label from "Save" -> "Saved" in MockNocaState!
        self.assertTrue(self.state1.saved)

        # Replay recorded step ("Save") against live UI ("Saved") -> self-heals via fuzzy matcher!
        replay = json.loads(
            self._call("desktop_workflow", {"op": "replay", "recipe_name": "save_doc", "window_id": "win-editor"})["content"][0]["text"]
        )
        self.assertTrue(replay["ok"], replay)
        self.assertEqual(replay.get("completed_steps", replay.get("steps_executed")), 1)

    def test_04_quadrant_zoom_and_unchanged_frame_dedup(self) -> None:
        """First visual call returns image; identical second call returns unchanged=True with 0 image bytes; quadrant='tl' crops."""
        self._call("desktop_state", {"window_id": "win-editor"})

        # 1st full screenshot
        v1 = self._call("desktop_visual", {"window_id": "win-editor"})
        self.assertEqual(len(v1["content"]), 2)
        self.assertEqual(v1["content"][1]["type"], "image")
        meta1 = json.loads(v1["content"][0]["text"])
        self.assertFalse(meta1.get("unchanged", False))

        # 2nd identical screenshot -> deduplicated! (only text content, 0 image payload)
        v2 = self._call("desktop_visual", {"window_id": "win-editor"})
        self.assertEqual(len(v2["content"]), 1)
        meta2 = json.loads(v2["content"][0]["text"])
        self.assertTrue(meta2.get("unchanged"))

        # Quadrant zoom with force=True -> returns cropped image
        v3 = self._call("desktop_visual", {"window_id": "win-editor", "quadrant": "tl", "force": True})
        self.assertEqual(len(v3["content"]), 2)
        meta3 = json.loads(v3["content"][0]["text"])
        self.assertEqual(meta3.get("crop_offset"), [0, 0])
        self.assertLess(meta3["sent_size"][0], meta1["orig_size"][0])

    def test_05_stage2_local_ocr_and_box_click(self) -> None:
        """Stage 2 mode='ocr' works even in text-only profile, registers OCR boxes (ID >= 1000), and supports clicking."""
        self.cfg_mgr.update_runtime({"perception": {"vision_enabled": False, "ocr_fallback_enabled": True}})
        fake_boxes = [OcrBox(box_id=1000, text="Export PDF", confidence=0.96, bounds={"x": 120, "y": 80, "w": 90, "h": 24})]

        with mock.patch("noca_desktop_mcp.server.run_local_ocr", return_value=(fake_boxes, "windows_winrt")):
            res = json.loads(self._call("desktop_visual", {"window_id": "win-editor", "mode": "ocr"})["content"][0]["text"])
            self.assertTrue(res["ok"])
            self.assertEqual(res["provider"], "windows_winrt")
            self.assertEqual(len(res["boxes"]), 1)
            self.assertEqual(res["boxes"][0]["box_id"], 1000)

        # Now click OCR box 1000 via desktop_act (routes to pointer click at box center)
        before_calls = len(self.state1.calls)
        click_res = json.loads(self._call("desktop_act", {"window_id": "win-editor", "box_id": 1000, "action": "press"})["content"][0]["text"])
        self.assertTrue(click_res["ok"], click_res)
        self.assertGreater(len(self.state1.calls), before_calls)

    def test_06_handoff_wait_auto_resumes_after_2fa(self) -> None:
        """handoff_wait polls until the user completes 2FA and the expected UI control appears."""
        def _simulate_user_2fa() -> None:
            time.sleep(0.35)
            self.state1.scroll_page = 2  # surfaces "Q4 Invoice Final"

        t = threading.Thread(target=_simulate_user_2fa, daemon=True)
        t.start()
        res = json.loads(
            self._call(
                "desktop_workflow",
                {
                    "op": "handoff_wait",
                    "window_id": "win-editor",
                    "reason": "Complete 2FA login",
                    "resume_pattern": "Q4 Invoice Final",
                    "timeout_ms": 4000,
                },
            )["content"][0]["text"]
        )
        t.join(timeout=2)
        self.assertTrue(res["ok"], res)
        self.assertTrue(res.get("resumed"))

    def test_07_controller_supervisor_auto_restart_and_cleanup(self) -> None:
        """ControllerSupervisor restarts a crashed child process and terminates it cleanly on stop()."""
        sup = ControllerSupervisor([sys.executable, "-c", "import time; time.sleep(30)"], max_restarts=2)
        try:
            pid1 = sup.start()
            self.assertGreater(pid1, 0)
            st1 = sup.ensure_alive()
            self.assertTrue(st1["running"])
            self.assertEqual(st1["pid"], pid1)

            # Simulate unexpected crash
            assert sup._proc is not None
            sup._proc.kill()
            sup._proc.wait(timeout=3)

            st2 = sup.ensure_alive()
            self.assertTrue(st2["running"])
            self.assertTrue(st2.get("recovered"))
            self.assertEqual(st2["restarts"], 1)
            self.assertNotEqual(st2["pid"], pid1)
        finally:
            sup.stop()
            self.assertIsNone(sup._proc)


if __name__ == "__main__":
    unittest.main()
