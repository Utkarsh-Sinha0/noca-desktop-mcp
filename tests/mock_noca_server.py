"""Real local Threaded HTTP Mock NOCA Computer Controller (:8000) for E2E, chaos, and concurrency stress tests."""

from __future__ import annotations

import io
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from PIL import Image


class MockNocaState:
    def __init__(self) -> None:
        self.token = "test-secret-token"
        self.lock = threading.Lock()
        self.state_counter = 0
        self.scroll_page = 0
        self.fail_next_with_ttl = False
        self.fail_next_with_focus = False
        self.fail_mid_drag = False
        self.doc_title = "draft.docx"
        self.saved = False
        self.noop_mode = False
        self.mouse_button_held = False
        self.calls: list[dict[str, Any]] = []

    def next_state(self) -> str:
        with self.lock:
            self.state_counter += 1
            return f"state-{self.state_counter}"

    def current_nodes(self) -> list[dict[str, Any]]:
        if self.scroll_page == 0:
            list_items = [
                {"depth": 2, "role": "ListItem", "name": "Q1 Report", "ref": "n_q1", "actions": ["select"]},
                {"depth": 2, "role": "ListItem", "name": "Q2 Report", "ref": "n_q2", "actions": ["select"]},
            ]
        elif self.scroll_page == 1:
            list_items = [
                {"depth": 2, "role": "ListItem", "name": "Q3 Report", "ref": "n_q3", "actions": ["select"]},
            ]
        else:
            list_items = [
                {"depth": 2, "role": "ListItem", "name": "Q4 Invoice Final", "ref": "n_q4", "actions": ["select"]},
            ]

        return [
            {"depth": 0, "role": "Pane", "name": "", "ref": "n_pane", "actions": []},
            {
                "depth": 1,
                "role": "Edit",
                "name": "Filename",
                "value": self.doc_title,
                "ref": "n_filename",
                "actions": ["set_text", "focus"],
                "bounds": {"x": 100, "y": 80, "w": 300, "h": 40},
            },
            {
                "depth": 1,
                "role": "Edit",
                "name": "API Key Note",
                "value": "Bearer sk-proj-1234567890abcdefghijklmnop",
                "ref": "n_secret",
                "actions": ["set_text"],
                "bounds": {"x": 100, "y": 140, "w": 300, "h": 40},
            },
            {
                "depth": 1,
                "role": "Edit",
                "name": "Password",
                "value": "super_secret_pw",
                "protected": True,
                "ref": "n_pw",
                "actions": ["set_text"],
                "bounds": {"x": 100, "y": 200, "w": 300, "h": 40},
            },
            {
                "depth": 1,
                "role": "Button",
                "name": "Save" if not self.saved else "Saved",
                "ref": "n_save",
                "actions": ["press"],
                "bounds": {"x": 420, "y": 80, "w": 100, "h": 40},
            },
            {
                "depth": 1,
                "role": "Button",
                "name": "Delete Database",
                "ref": "n_delete",
                "actions": ["press"],
                "bounds": {"x": 420, "y": 140, "w": 160, "h": 40},
            },
            *list_items,
        ]


def start_mock_noca_server() -> tuple[ThreadingHTTPServer, str, MockNocaState]:
    state = MockNocaState()

    class Handler(BaseHTTPRequestHandler):
        def _send_json(self, code: int, payload: dict[str, Any]) -> None:
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _auth_ok(self) -> bool:
            return self.headers.get("Authorization") == f"Bearer {state.token}"

        def do_GET(self) -> None:  # noqa: N802
            if self.path == "/health":
                self._send_json(200, {"ok": True, "service": "mock-noca-computer", "version": "v0.0.1"})
                return
            if not self._auth_ok():
                self._send_json(401, {"ok": False, "error": {"code": "UNAUTHORIZED", "message": "Bad token"}})
                return
            if self.path == "/accessibility/windows":
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "data": {
                            "windows": [
                                {"window_id": "win-editor", "title": "Editor - draft.docx", "process_name": "notepad.exe", "pid": 1111, "monitor": 1, "focused": True},
                                {"window_id": "win-xss", "title": "<img src=x onerror=alert(1)></script>", "process_name": "evil.exe", "pid": 4444, "monitor": 1, "focused": False},
                                {"window_id": "win-opencode", "title": "OpenCode GUI", "process_name": "opencode.exe", "pid": 2222, "monitor": 0, "focused": False},
                                {"window_id": "win-1pass", "title": "1Password Vault", "process_name": "1password.exe", "pid": 3333, "monitor": 0, "focused": False},
                            ]
                        },
                    },
                )
                return
            if self.path.startswith("/screenshot"):
                img = Image.new("RGB", (2000, 1200), color=(30, 41, 59))
                buf = io.BytesIO()
                img.save(buf, format="PNG")
                raw = buf.getvalue()
                self.send_response(200)
                self.send_header("Content-Type", "image/png")
                self.send_header("X-State-Id", state.next_state())
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                return
            self._send_json(404, {"ok": False, "error": {"code": "NOT_FOUND", "message": self.path}})

        def do_POST(self) -> None:  # noqa: N802
            if not self._auth_ok():
                self._send_json(401, {"ok": False, "error": {"code": "UNAUTHORIZED", "message": "Bad token"}})
                return
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
            with state.lock:
                state.calls.append({"path": self.path, "body": body})

            if self.path == "/accessibility/snapshot":
                sid = state.next_state()
                self._send_json(200, {"ok": True, "data": {"state": {"header": {"state_id": sid}, "nodes": state.current_nodes()}}})
                return
            if self.path == "/actions":
                if state.fail_next_with_ttl:
                    state.fail_next_with_ttl = False
                    self._send_json(409, {"ok": False, "error": {"code": "STATE_TTL_EXPIRED", "message": "Snapshot expired"}})
                    return
                if state.fail_next_with_focus:
                    state.fail_next_with_focus = False
                    self._send_json(409, {"ok": False, "error": {"code": "FOCUS_STOLEN", "message": "Popup occluded target"}})
                    return
                act = (body.get("actions") or [{}])[0]
                if not state.noop_mode:
                    if act.get("type") == "set_text" and act.get("target", {}).get("ref") == "n_filename":
                        state.doc_title = str(act.get("text", ""))
                    if act.get("type") == "press" and act.get("target", {}).get("ref") == "n_save":
                        state.saved = True
                self._send_json(200, {"ok": True, "execution": {"status": "executed"}, "data": {"final_successor_state_id": state.next_state()}})
                return
            if self.path == "/mouse/down":
                state.mouse_button_held = True
                self._send_json(200, {"ok": True, "execution": {"status": "executed"}})
                return
            if self.path == "/mouse/move":
                if state.fail_mid_drag:
                    state.fail_mid_drag = False
                    self._send_json(409, {"ok": False, "error": {"code": "FOCUS_STOLEN", "message": "Mid-drag focus steal"}})
                    return
                self._send_json(200, {"ok": True, "execution": {"status": "executed"}})
                return
            if self.path == "/mouse/up":
                state.mouse_button_held = False
                self._send_json(200, {"ok": True, "execution": {"status": "executed"}})
                return
            if self.path == "/mouse/scroll":
                state.scroll_page = min(2, state.scroll_page + 1)
                self._send_json(200, {"ok": True, "execution": {"status": "executed"}, "data": {"final_successor_state_id": state.next_state()}})
                return
            if self.path in {"/mouse/click", "/keyboard/type", "/keyboard/press"}:
                self._send_json(200, {"ok": True, "execution": {"status": "executed"}, "data": {"final_successor_state_id": state.next_state()}})
                return
            self._send_json(404, {"ok": False, "error": {"code": "NOT_FOUND", "message": self.path}})

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = httpd.server_address[1]
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    return httpd, f"http://127.0.0.1:{port}", state
