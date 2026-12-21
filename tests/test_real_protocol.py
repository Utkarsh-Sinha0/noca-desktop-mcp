"""Regression suite for the production NVIDIA NOCA computer-controller wire protocol.

The offline mock uses a simplified schema (`data.windows`, flat nodes). The real NOCA controller
returns paired `data.roots` (windows_uia + windows-win32), structured `outline` nodes, JSON
screenshot envelopes (`/screenshot/?root_id=`) and `/actions` transaction results. These tests
lock in the adapter normalization so live protocol drift is caught offline.
"""

from __future__ import annotations

import base64
import io
import json
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from PIL import Image

from noca_desktop_mcp.config import ConfigManager
from noca_desktop_mcp.server import NocaMcpServer


def _png_bytes(w: int = 800, h: int = 600, color=(240, 240, 240)) -> bytes:
    img = Image.new("RGB", (w, h), color=color)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


class _RealProtocolState:
    def __init__(self) -> None:
        self.token = "real-proto-token"
        self.calls: list[dict] = []
        self.lock = threading.Lock()
        self.snapshot_count = 0


def start_real_protocol_server() -> tuple[ThreadingHTTPServer, str, _RealProtocolState]:
    state = _RealProtocolState()
    png = _png_bytes()
    png_b64 = base64.b64encode(png).decode("ascii")

    UIA_ROOT = "root_uia_notepad_0001"
    VIS_ROOT = "root_vis_notepad_0001"

    class Handler(BaseHTTPRequestHandler):
        def _send_json(self, code: int, payload: dict) -> None:
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _auth_ok(self) -> bool:
            return self.headers.get("Authorization") == f"Bearer {state.token}"

        def do_GET(self) -> None:  # noqa: N802
            if not self._auth_ok():
                self._send_json(
                    401,
                    {
                        "ok": False,
                        "error": {"code": "unauthorized", "message": "Bad token"},
                    },
                )
                return
            if self.path == "/health/ready":
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "data": {
                            "ready": True,
                            "components": [
                                {"name": "semantic_worker", "status": "ready"}
                            ],
                        },
                        "warnings": [],
                    },
                )
                return
            if self.path == "/screenshot/screen":
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "data": {
                            "displays": [
                                {
                                    "display_id": "DISPLAY1",
                                    "bounds_desktop_px": {
                                        "x": 0,
                                        "y": 0,
                                        "width": 1920,
                                        "height": 1080,
                                    },
                                    "scale": 1.0,
                                    "primary": True,
                                },
                                {
                                    "display_id": "DISPLAY2",
                                    "bounds_desktop_px": {
                                        "x": -1920,
                                        "y": 0,
                                        "width": 1920,
                                        "height": 1080,
                                    },
                                    "scale": 1.0,
                                    "primary": False,
                                },
                            ]
                        },
                    },
                )
                return
            if self.path.startswith("/accessibility/windows"):
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "data": {
                            "roots": [
                                {
                                    "root_id": UIA_ROOT,
                                    "provider": "windows_uia",
                                    "title": "notes.txt - Notepad",
                                    "application_id": "app_np",
                                    "pid": 4242,
                                    "bounds": {
                                        "x": 100.0,
                                        "y": 50.0,
                                        "width": 800.0,
                                        "height": 600.0,
                                    },
                                    "focused": True,
                                    "active": True,
                                    "capabilities": [
                                        "semantic_action",
                                        "semantic_observe",
                                    ],
                                },
                                {
                                    "root_id": VIS_ROOT,
                                    "provider": "windows-win32",
                                    "title": "notes.txt - Notepad",
                                    "app_name": "Notepad.exe",
                                    "application_id": "app_np",
                                    "pid": 4242,
                                    "bounds": {
                                        "x": 100.0,
                                        "y": 50.0,
                                        "width": 800.0,
                                        "height": 600.0,
                                    },
                                    "focused": True,
                                    "active": True,
                                    "capabilities": ["visual_action", "visual_observe"],
                                },
                            ]
                        },
                    },
                )
                return
            if self.path.startswith("/screenshot/"):
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "data": {
                            "state": {
                                "header": {
                                    "state_id": "state_vis_0001",
                                    "lane": "visual",
                                    "root_id": VIS_ROOT,
                                },
                                "image": {
                                    "disposition": "inline",
                                    "media_type": "image/png",
                                    "base64": png_b64,
                                    "decoded_bytes": len(png),
                                },
                                "geometry": {
                                    "image_width_px": 800,
                                    "image_height_px": 600,
                                    "capture_origin_desktop_px": {"x": 100, "y": 50},
                                },
                            }
                        },
                    },
                )
                return
            self._send_json(
                404, {"ok": False, "error": {"code": "not_found", "message": self.path}}
            )

        def do_POST(self) -> None:  # noqa: N802
            if not self._auth_ok():
                self._send_json(
                    401,
                    {
                        "ok": False,
                        "error": {"code": "unauthorized", "message": "Bad token"},
                    },
                )
                return
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
            with state.lock:
                state.calls.append({"path": self.path, "body": body})

            if self.path == "/accessibility/snapshot":
                with state.lock:
                    state.snapshot_count += 1
                    n = state.snapshot_count
                # Bounds are desktop pixels: button at (200,150) -> window-relative (100,100)
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "data": {
                            "retained": True,
                            "state": {
                                "header": {
                                    "state_id": f"state_sem_{n:04d}",
                                    "lane": "semantic",
                                    "root_id": UIA_ROOT,
                                },
                                "outline": [
                                    {
                                        "ref": "@e1",
                                        "depth": 0,
                                        "role": "window",
                                        "name": {
                                            "status": "present",
                                            "value": "notes.txt - Notepad",
                                        },
                                        "value": {"status": "not_supported"},
                                        "actions": ["focus"],
                                        "bounds": {
                                            "x": 100.0,
                                            "y": 50.0,
                                            "width": 800.0,
                                            "height": 600.0,
                                        },
                                        "protected": False,
                                        "visible": True,
                                        "focused": True,
                                    },
                                    {
                                        "ref": "@e2",
                                        "depth": 1,
                                        "role": "button",
                                        "name": {"status": "present", "value": "Save"},
                                        "value": {"status": "not_supported"},
                                        "actions": ["focus", "invoke", "press"],
                                        "bounds": {
                                            "x": 200.0,
                                            "y": 150.0,
                                            "width": 80.0,
                                            "height": 30.0,
                                        },
                                        "protected": False,
                                        "visible": True,
                                        "focused": False,
                                    },
                                    {
                                        "ref": "@e3",
                                        "depth": 1,
                                        "role": "edit",
                                        "name": {
                                            "status": "present",
                                            "value": "API Key",
                                        },
                                        "value": {
                                            "status": "present",
                                            "value": "sk-proj-1234567890abcdefghijklmnop",
                                        },
                                        "actions": ["focus", "set_text"],
                                        "bounds": {
                                            "x": 300.0,
                                            "y": 250.0,
                                            "width": 200.0,
                                            "height": 30.0,
                                        },
                                        "protected": False,
                                        "visible": True,
                                        "focused": False,
                                    },
                                    {
                                        "ref": "@e4",
                                        "depth": 1,
                                        "role": "edit",
                                        "name": {
                                            "status": "present",
                                            "value": "Password",
                                        },
                                        "value": {"status": "redacted"},
                                        "actions": ["focus"],
                                        "bounds": {
                                            "x": 300.0,
                                            "y": 300.0,
                                            "width": 200.0,
                                            "height": 30.0,
                                        },
                                        "protected": False,
                                        "visible": True,
                                        "focused": False,
                                    },
                                    {
                                        "ref": "@e5",
                                        "depth": 1,
                                        "role": "pane",
                                        "name": {"status": "not_collected"},
                                        "value": {"status": "not_supported"},
                                        "actions": ["focus"],
                                        "bounds": {
                                            "x": 100.0,
                                            "y": 50.0,
                                            "width": 10.0,
                                            "height": 10.0,
                                        },
                                        "protected": False,
                                        "visible": True,
                                    },
                                ],
                            },
                        },
                    },
                )
                return
            if self.path == "/actions":
                requested_action = body["actions"][0]["action"]
                # Mirror the real Windows UIA provider: `press` is advertised but rejected with 422.
                if requested_action == "press":
                    self._send_json(
                        422,
                        {
                            "ok": False,
                            "error": {
                                "code": "unsupported_capability",
                                "message": "A required Phase 1 capability is unavailable.",
                                "retryable": False,
                                "details": {
                                    "capability": "semantic.press",
                                    "provider": "windows_uia",
                                },
                            },
                        },
                    )
                    return
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "data": {
                            "results": [
                                {
                                    "index": 0,
                                    "action": requested_action,
                                    "admitted": True,
                                    "grounded": True,
                                    "dispatched": True,
                                    "execution": {
                                        "status": "dispatched",
                                        "provider": "windows_uia",
                                    },
                                    "cleanup": {"status": "not_needed"},
                                }
                            ],
                            "final_successor_state_id": "state_sem_0099",
                        },
                        "warnings": [],
                    },
                )
                return
            if self.path == "/mouse/click":
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "data": {
                            "results": [
                                {
                                    "index": 0,
                                    "dispatched": True,
                                    "execution": {"status": "dispatched"},
                                    "cleanup": {"status": "not_needed"},
                                }
                            ],
                            "final_successor_state_id": "state_vis_0002",
                        },
                        "warnings": [],
                    },
                )
                return
            self._send_json(
                404, {"ok": False, "error": {"code": "not_found", "message": self.path}}
            )

        def log_message(self, format: str, *args) -> None:  # noqa: A002
            return

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, f"http://127.0.0.1:{port}", state


class TestRealNocaProtocol(unittest.TestCase):
    def setUp(self) -> None:
        self.httpd, self.url, self.state = start_real_protocol_server()
        os.environ["NOCA_SERVICE_TOKEN"] = self.state.token
        self.tmpdir = tempfile.TemporaryDirectory()
        self.tmp = Path(self.tmpdir.name)
        cfg_mgr = ConfigManager(
            profile="deepseek-vision",
            cli_overrides={
                "backends": {"noca_url": self.url},
                "execution": {
                    "rate_limit_actions_per_min": 5000,
                    "circuit_breaker_enabled": False,
                },
            },
        )
        self.server = NocaMcpServer(
            cfg_mgr,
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

    def test_roots_pairing_snapshot_normalization_and_action_mapping(self) -> None:
        wins = json.loads(self._call("desktop_state", {})["content"][0]["text"])[
            "windows"
        ]
        self.assertEqual(len(wins), 1)
        win = wins[0]
        self.assertEqual(
            win["window_id"], "root_vis_notepad_0001"
        )  # canonical = visual root
        self.assertEqual(win["process_name"], "Notepad.exe")
        self.assertEqual(
            win["monitor"], 1
        )  # displays sorted left-to-right: [-1920..0] is 0, [0..1920] is 1
        self.assertTrue(win["focused"])

        obs = json.loads(
            self._call("desktop_state", {"window_id": win["window_id"]})["content"][0][
                "text"
            ]
        )
        self.assertTrue(obs["ok"])
        self.assertIn("Save", obs["ui"])
        self.assertIn("[REDACTED:OPENAI_KEY]", obs["ui"])
        self.assertIn("[PROTECTED]", obs["ui"])
        self.assertNotIn("sk-proj-", obs["ui"])
        # Unnamed container panes are pruned; box_map bounds are converted to window-relative capture px.
        bmap = self.server.perception.get_box_map(f"default::{win['window_id']}")
        save_entry = next(e for e in bmap.values() if e["name"] == "Save")
        self.assertEqual(save_entry["bounds"], {"x": 100, "y": 100, "w": 80, "h": 30})
        self.assertEqual(obs["node_count"], 4)

        # desktop_act with action="press" must map to advertised "invoke" and use the real transaction payload.
        act = json.loads(
            self._call(
                "desktop_act",
                {
                    "window_id": win["window_id"],
                    "target_name": "Save",
                    "action": "press",
                },
            )["content"][0]["text"]
        )
        self.assertTrue(act["ok"], act)
        actions_call = next(c for c in self.state.calls if c["path"] == "/actions")
        self.assertEqual(actions_call["body"]["actions"][0]["action"], "invoke")
        self.assertEqual(actions_call["body"]["actions"][0]["target"]["ref"], "@e2")
        self.assertIn("deadline_ms", actions_call["body"])

    def test_screenshot_envelope_som_overlay_and_visual_pointer_action(self) -> None:
        wins = json.loads(self._call("desktop_state", {})["content"][0]["text"])[
            "windows"
        ]
        wid = wins[0]["window_id"]
        self._call("desktop_state", {"window_id": wid})

        vis = self._call("desktop_visual", {"window_id": wid})
        self.assertEqual(len(vis["content"]), 2)
        meta = json.loads(vis["content"][0]["text"])
        self.assertTrue(meta["processed"])
        self.assertGreaterEqual(meta["som_boxes_drawn"], 3)
        self.assertEqual(meta["orig_size"], [800, 600])

        # Unchanged frame -> 0 image bytes
        vis2 = self._call("desktop_visual", {"window_id": wid})
        self.assertEqual(len(vis2["content"]), 1)
        self.assertTrue(json.loads(vis2["content"][0]["text"])["unchanged"])

        # Pointer click must use the visual-lane state_id and real NOCA point target shape.
        click = json.loads(
            self._call(
                "desktop_input", {"window_id": wid, "kind": "click", "x": 120, "y": 90}
            )["content"][0]["text"]
        )
        self.assertTrue(click["ok"], click)
        click_call = next(c for c in self.state.calls if c["path"] == "/mouse/click")
        self.assertEqual(click_call["body"]["state_id"], "state_vis_0001")
        self.assertEqual(
            click_call["body"]["target"]["point"],
            {"space": "capture_px", "x": 120, "y": 90},
        )
        self.assertNotIn("restore_cursor", click_call["body"])
        self.assertEqual(click_call["body"]["count"], 1)


if __name__ == "__main__":
    unittest.main()
