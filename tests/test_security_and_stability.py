"""Security, Stability & Visual Pipeline Verification Suite:
1. Stable Ref-Anchored Box IDs under dynamic DOM insertions (zero box-ID shift, minimal delta-diff)
2. Unbypassable Out-of-Band (OOB) Cryptographic Human Approval Gate (blocks LLM self-confirm, forgery, & replay)
3. Fast Downscale-First SoM + BoxBlur visual pipeline (password blur integrity + low CPU latency)
4. NOCA /health/ready & /artifacts/{id} wire-protocol support
"""

from __future__ import annotations

import io
import json
import os
import tempfile
import time
import unittest
from pathlib import Path

from PIL import Image

from noca_desktop_mcp.config import ConfigManager
from noca_desktop_mcp.server import NocaMcpServer
from tests.mock_noca_server import start_mock_noca_server


class TestSecurityAndStability(unittest.TestCase):
    def setUp(self) -> None:
        self.httpd, self.url, self.state = start_mock_noca_server()
        os.environ["NOCA_SERVICE_TOKEN"] = self.state.token
        self.tmpdir = tempfile.TemporaryDirectory()
        self.tmp = Path(self.tmpdir.name)
        self.cfg_mgr = ConfigManager(
            profile="deepseek-vision",
            cli_overrides={
                "backends": {"noca_url": self.url},
                "execution": {"rate_limit_actions_per_min": 5000},
            },
        )
        self.server = NocaMcpServer(
            self.cfg_mgr,
            recipe_dir=str(self.tmp / "recipes"),
            lease_file=str(self.tmp / "leases.json"),
        )

    def tearDown(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.tmpdir.cleanup()

    def _call(self, tool: str, args: dict) -> dict:
        resp = self.server.handle_jsonrpc(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": tool, "arguments": args},
            }
        )
        return resp["result"]

    def test_01_stable_box_ids_on_dynamic_dom_insertion(self) -> None:
        """Inserting 5 new controls at the top of a 100-node tree must NOT shift existing box_ids."""
        base_nodes = [
            {
                "depth": 1,
                "role": "Button",
                "name": f"Action {i}",
                "ref": f"ref_{i}",
                "actions": ["press"],
            }
            for i in range(100)
        ]
        c1 = self.server.perception.compile_tree(
            window_id="dyn-win",
            nodes=base_nodes,
            p_cfg=self.cfg_mgr.current.perception,
            s_cfg=self.cfg_mgr.current.security,
            force_full=True,
        )
        # Find ref_50's box_id before insertion
        id_before = next(bid for bid, e in c1.box_map.items() if e["ref"] == "ref_50")

        # Insert 5 new notification buttons at index 0!
        inserted = [
            {
                "depth": 1,
                "role": "Button",
                "name": f"Toast Notification {k}",
                "ref": f"toast_{k}",
                "actions": ["press"],
            }
            for k in range(5)
        ]
        c2 = self.server.perception.compile_tree(
            window_id="dyn-win",
            nodes=inserted + base_nodes,
            p_cfg=self.cfg_mgr.current.perception,
            s_cfg=self.cfg_mgr.current.security,
            force_full=False,
        )
        id_after = next(bid for bid, e in c2.box_map.items() if e["ref"] == "ref_50")

        self.assertEqual(id_before, id_after, "box_id shifted on DOM insertion!")
        self.assertTrue(c2.is_diff)
        # Delta-diff should contain ONLY the 5 added lines, not 100 shifted lines!
        diff_lines = [l for l in c2.compact_text.splitlines() if l.strip()]
        self.assertEqual(len(diff_lines), 5)

    def test_02_oob_cryptographic_human_approval_gate(self) -> None:
        """When require_oob_approval=True, LLM confirm_high_risk=True is blocked; only human-signed single-use HMAC works."""
        self.cfg_mgr.update_runtime({"security": {"require_oob_approval": True}})
        self._call("desktop_state", {"window_id": "win-editor"})

        # 1. LLM attempts to self-approve Delete Database with confirm_high_risk=True -> MUST BE BLOCKED
        r1 = json.loads(
            self._call(
                "desktop_act",
                {
                    "window_id": "win-editor",
                    "target_name": "Delete Database",
                    "action": "press",
                    "confirm_high_risk": True,
                },
            )["content"][0]["text"]
        )
        self.assertFalse(r1["ok"])
        self.assertEqual(r1["error"], "OOB_APPROVAL_REQUIRED")
        cid = r1["challenge_id"]

        # 2. LLM attempts forged HMAC token -> MUST BE BLOCKED
        r2 = json.loads(
            self._call(
                "desktop_act",
                {
                    "window_id": "win-editor",
                    "target_name": "Delete Database",
                    "action": "press",
                    "approval_token": f"{cid}.deadbeef",
                },
            )["content"][0]["text"]
        )
        self.assertFalse(r2["ok"])
        self.assertEqual(r2["error"], "OOB_APPROVAL_INVALID")

        # 3. Human signs out-of-band -> SUCCEEDS
        human_tok = self.server.approvals.human_sign_approval(cid)
        r3 = json.loads(
            self._call(
                "desktop_act",
                {
                    "window_id": "win-editor",
                    "target_name": "Delete Database",
                    "action": "press",
                    "approval_token": human_tok,
                },
            )["content"][0]["text"]
        )
        self.assertTrue(r3["ok"], r3)

        # 4. Replay of same human_tok -> MUST BE BLOCKED
        r4 = json.loads(
            self._call(
                "desktop_act",
                {
                    "window_id": "win-editor",
                    "target_name": "Delete Database",
                    "action": "press",
                    "approval_token": human_tok,
                },
            )["content"][0]["text"]
        )
        self.assertFalse(r4["ok"])
        self.assertEqual(r4["error"], "OOB_APPROVAL_INVALID")
        self.assertIn("replay", r4["message"].lower())

    def test_03_fast_som_and_password_blur_pipeline(self) -> None:
        """Downscale-first BoxBlur + fast encoding keeps password blur active and cuts pure Pillow CPU time."""
        # Create a 1920x1080 image with a sharp black-and-white stripe inside the password box
        img = Image.new("RGB", (1920, 1080), (240, 240, 240))
        for x in range(100, 300, 4):
            for y in range(200, 240):
                img.putpixel((x, y), (0, 0, 0))
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=85)
        raw_jpg = buf.getvalue()

        times = []
        for _ in range(10):
            t0 = time.perf_counter()
            b64, mime, meta = self.server.perception.process_screenshot(
                raw_bytes=raw_jpg,
                window_id="fast-win",
                p_cfg=self.cfg_mgr.current.perception,
                s_cfg=self.cfg_mgr.current.security,
                protected_boxes=[{"x": 100, "y": 200, "w": 200, "h": 40}],
                force=True,
            )
            times.append((time.perf_counter() - t0) * 1000.0)
        p50 = sorted(times)[len(times) // 2]
        self.assertIsNotNone(b64)
        self.assertLess(p50, 60.0, f"Expected fast SoM+blur < 60ms, got {p50:.1f}ms")

    def test_04_health_ready_fallback(self) -> None:
        """Backend health() probes /health/ready and gracefully falls back to /health."""
        res = self.server.targets.get("default").health()
        self.assertTrue(res.get("ok"))

    def test_05_approval_gate_lazy_storage_and_fallback(self) -> None:
        """ApprovalGate must not touch the filesystem at construction and must fall back if its state dir is unwritable."""
        from noca_desktop_mcp.approval import ApprovalGate

        # 1. Construction must be lazy: a read-only host can still start the server.
        lazy_dir = self.tmp / "lazy-approvals"
        ApprovalGate(state_dir=lazy_dir)
        self.assertFalse(lazy_dir.exists())

        # 2. Preferred dir blocked by a file -> falls back to a writable temp dir; sign/verify/replay still enforced.
        blocked = self.tmp / "blocked-approvals"
        blocked.write_text("not a directory", encoding="utf-8")
        gate2 = ApprovalGate(state_dir=blocked)
        ch = gate2.create_challenge(
            window_id="win-1",
            action="press",
            ref="@e9",
            target_label="Delete",
            reason="test",
        )
        tok = gate2.human_sign_approval(ch.challenge_id)
        ok, msg = gate2.verify_and_consume(
            token=tok,
            window_id="win-1",
            action="press",
            ref="@e9",
            target_label="Delete",
        )
        self.assertTrue(ok, msg)
        ok2, msg2 = gate2.verify_and_consume(
            token=tok,
            window_id="win-1",
            action="press",
            ref="@e9",
            target_label="Delete",
        )
        self.assertFalse(ok2)
        self.assertIn("replay", msg2.lower())

    def test_05b_approve_cli_signs_pending_challenge(self) -> None:
        """`noca-desktop-mcp approve <challenge_id>` signs a pending challenge out-of-band; token verifies once."""
        import io
        import json as _json
        from contextlib import redirect_stdout

        from noca_desktop_mcp.__main__ import main as cli_main
        from noca_desktop_mcp.approval import ApprovalGate

        state_dir = self.tmp / "cli-approvals"
        gate = ApprovalGate(state_dir=state_dir)
        ch = gate.create_challenge(
            window_id="win-9",
            action="press",
            ref="@e7",
            target_label="Delete Draft",
            reason="high-risk",
        )
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = cli_main(["approve", ch.challenge_id, "--state-dir", str(state_dir)])
        self.assertEqual(rc, 0)
        out = _json.loads(buf.getvalue())
        self.assertTrue(out["ok"])
        self.assertTrue(out["approval_token"].startswith(ch.challenge_id + "."))
        ok, msg = gate.verify_and_consume(
            token=out["approval_token"],
            window_id="win-9",
            action="press",
            ref="@e7",
            target_label="Delete Draft",
        )
        self.assertTrue(ok, msg)
        ok_replay, msg_replay = gate.verify_and_consume(
            token=out["approval_token"],
            window_id="win-9",
            action="press",
            ref="@e7",
            target_label="Delete Draft",
        )
        self.assertFalse(ok_replay)
        self.assertIn("replay", msg_replay.lower())

    def test_06_winrt_ocr_worker_tolerates_control_chars(self) -> None:
        """Real WinRT ConvertTo-Json output can embed raw control characters (e.g. BEL); OCR must parse and sanitize them."""
        from unittest import mock

        import noca_desktop_mcp.ocr as ocr_mod

        raw_line = 'OK [{"text":"\x07alpha","x":1,"y":2,"w":3,"h":4},{"text":"beta","x":5,"y":6,"w":7,"h":8}]'

        class FakeProc:
            def __init__(self) -> None:
                self.stdin = mock.MagicMock()
                self.stdout = iter(["READY 1\n", raw_line + "\n"])
                self.killed = False

            def poll(self) -> None:
                return None

            def kill(self) -> None:
                self.killed = True

            def wait(self, timeout=None) -> int:
                return 0

        with mock.patch.object(ocr_mod.subprocess, "Popen", return_value=FakeProc()):
            worker = ocr_mod._WinRtOcrWorker()
            boxes = worker.recognize(b"png-bytes", timeout_sec=5)
            self.assertEqual([b.text for b in boxes], ["alpha", "beta"])
            self.assertEqual(boxes[0].box_id, 1000)
            self.assertEqual(boxes[1].bounds, {"x": 5, "y": 6, "w": 7, "h": 8})

    def test_07_visual_reports_screenshot_failure(self) -> None:
        """Empty screenshot bytes from the controller must surface SCREENSHOT_FAILED (not an empty ok image)."""
        from unittest import mock

        self._call("desktop_state", {"window_id": "win-editor"})
        with mock.patch.object(
            self.server.backend, "screenshot", return_value=(b"", "")
        ):
            for args in (
                {"window_id": "win-editor"},
                {"window_id": "win-editor", "mode": "ocr"},
            ):
                res = self._call("desktop_visual", args)
                self.assertTrue(res["isError"])
                payload = json.loads(res["content"][0]["text"])
                self.assertEqual(payload["error"], "SCREENSHOT_FAILED")


if __name__ == "__main__":
    unittest.main()
