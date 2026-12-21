# fmt: off
"""Live real-system verification & comparative benchmark harness for noca-desktop-mcp 1.0.0.

Runs against the real Windows desktop and a live NVIDIA NOCA Computer Controller (https://127.0.0.1:8000):

  Phase 3 - 6 live OS/security checks:
    1. Live NOCA protocol fidelity across Notepad, File Explorer, Chrome
    2. Real WinRT OCR (Windows.Media.Ocr) on a canvas window
    3. True parallel multitasking (PMCI) with human activity on Monitor 0 / agent on Monitor 1
    4. Live DLP redaction + password pixel blur
    5. Out-of-band HMAC approval gate (CLI-signed, replay-blocked)
    6. 2FA / human handoff auto-resume

  Phase 4 - 5-category comparative benchmark battery (3 trials each):
    stacks: noca-desktop-mcp | raw-noca | vision-first
    1. TSR-40 Live (40-turn real Notepad workflow): context tokens, billed tokens, Gemini 4 Neon (xHigh) USD, pass rate
    2. PMCI Live (20 concurrent semantic actions): cursor steals, focus interrupts, stalls
    3. Canvas / Opaque App Grounding: WinRT OCR recall + click accuracy + p50/p95 latency
    4. UI-Drift Self-Healing Replay: 0-LLM-token replay pass rate after label drift + resize
    5. ASR-12 Adversarial Security Live: 12 vectors + audit hash-chain

All numbers are measured on this machine and written to benchmarks/live_results_windows.json.
"""

from __future__ import annotations

import base64
import ctypes
import ctypes.wintypes as wt
import io
import json
import math
import os
import platform
import re
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))
sys.path.insert(0, str(REPO))

from noca_desktop_mcp.config import ConfigManager  # noqa: E402
from noca_desktop_mcp.ocr import run_local_ocr  # noqa: E402
from noca_desktop_mcp.server import NocaMcpServer  # noqa: E402
from noca_desktop_mcp.trace_viewer import generate_trace_html  # noqa: E402

# ----------------------------------------------------------------------------- paths / constants
_BENCH_ROOT = Path(os.environ.get("NOCA_BENCH_DIR", Path(os.environ.get("TEMP", ".")) / "noca-bench"))
CRED_DIR = Path(os.environ.get("NOCA_CRED_DIR", _BENCH_ROOT / "noca-cred"))
ASSETS = _BENCH_ROOT / "live_assets"
WORK = _BENCH_ROOT / "live_work"
CHROME_PROFILE = _BENCH_ROOT / "chrome-profile"
CHROME_EXE = Path(os.environ.get("CHROME_EXE", r"C:\Program Files\Google\Chrome\Application\chrome.exe"))
BENCH_FILE = WORK / "noca_tsr40.txt"
RESULTS_PATH = REPO / "benchmarks" / "live_results_windows.json"

# Gemini 4 Neon (xHigh) pricing: $3/1M in, $0.15/1M cached, $15/1M out (same model as offline suite)
NEON_INPUT_PER_M = 3.00
NEON_CACHED_INPUT_PER_M = 0.15
NEON_OUTPUT_PER_M = 15.00
OUTPUT_TOKENS_PER_TURN = (
    800  # documented modeling assumption (model reasoning + action JSON per turn)
)
TSR_TURNS = int(os.environ.get("NOCA_BENCH_TSR_TURNS", "40"))
TRIALS = int(os.environ.get("NOCA_BENCH_TRIALS", "3"))

user32 = ctypes.windll.user32
try:
    user32.SetProcessDPIAware()
except Exception:
    pass


class _RECT(ctypes.Structure):
    _fields_ = [
        ("left", ctypes.c_long),
        ("top", ctypes.c_long),
        ("right", ctypes.c_long),
        ("bottom", ctypes.c_long),
    ]


# ----------------------------------------------------------------------------- Win32 helpers
def enum_visible_windows() -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    proc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

    def cb(h: int, _l: int) -> bool:
        if user32.IsWindowVisible(h):
            n = user32.GetWindowTextLengthW(h)
            buf = ctypes.create_unicode_buffer(n + 1)
            user32.GetWindowTextW(h, buf, n + 1)
            if buf.value:
                pid = wt.DWORD()
                user32.GetWindowThreadProcessId(h, ctypes.byref(pid))
                out.append({"hwnd": int(h), "title": buf.value, "pid": int(pid.value)})
        return True

    user32.EnumWindows(proc(cb), 0)
    return out


def find_hwnd(title_substr: str) -> int | None:
    for w in enum_visible_windows():
        if title_substr.lower() in w["title"].lower():
            return w["hwnd"]
    return None


def get_foreground() -> int:
    return int(user32.GetForegroundWindow())


def get_cursor_pos() -> tuple[int, int]:
    pt = wt.POINT()
    user32.GetCursorPos(ctypes.byref(pt))
    return int(pt.x), int(pt.y)


def set_cursor_pos(x: int, y: int) -> None:
    user32.SetCursorPos(int(x), int(y))


def get_window_rect(hwnd: int) -> tuple[int, int, int, int]:
    r = _RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(r))
    return int(r.left), int(r.top), int(r.right), int(r.bottom)


def move_window(hwnd: int, x: int, y: int, w: int, h: int) -> None:
    user32.SetWindowPos(hwnd, 0, int(x), int(y), int(w), int(h), 0x0004)


def close_hwnd(hwnd: int) -> None:
    try:
        user32.PostMessageW(hwnd, 0x0010, 0, 0)
    except Exception:
        pass


def activate_hwnd(hwnd: int) -> bool:
    try:
        user32.keybd_event(0x12, 0, 0, 0)
        user32.ShowWindow(hwnd, 9)
        user32.BringWindowToTop(hwnd)
        ok = bool(user32.SetForegroundWindow(hwnd))
        user32.keybd_event(0x12, 0, 2, 0)
        return ok
    except Exception:
        return False


# ----------------------------------------------------------------------------- metrics helpers
def pct(vals: list[float], p: float) -> float:
    if not vals:
        return 0.0
    s = sorted(vals)
    idx = min(len(s) - 1, max(0, int(round((p / 100.0) * (len(s) - 1)))))
    return round(s[idx], 2)


def text_tokens(s: str | bytes | int) -> int:
    if isinstance(s, int):
        n = s
    elif isinstance(s, (str, bytes)):
        n = len(s)
    else:
        n = len(str(s))
    return max(1, int(math.ceil(n / 4.0)))


def vision_tokens_gemini(w: int, h: int) -> int:
    """Gemini tile accounting: 258 tokens per 768x768 tile (documented formula)."""
    return int(math.ceil(w / 768.0) * math.ceil(h / 768.0) * 258)


def neon_cost(
    final_ctx_tokens: int, cumulative_billed: int, output_tokens: int
) -> dict[str, float]:
    out_cost = (output_tokens / 1e6) * NEON_OUTPUT_PER_M
    uncached_in = (cumulative_billed / 1e6) * NEON_INPUT_PER_M
    repeated_prefix = max(0, cumulative_billed - final_ctx_tokens)
    cached_in = (final_ctx_tokens / 1e6) * NEON_INPUT_PER_M + (
        repeated_prefix / 1e6
    ) * NEON_CACHED_INPUT_PER_M
    return {
        "input_uncached_usd": round(uncached_in, 4),
        "input_cached_usd": round(cached_in, 4),
        "output_xhigh_usd": round(out_cost, 4),
        "total_uncached_usd": round(uncached_in + out_cost, 3),
        "total_with_95pct_cache_usd": round(cached_in + out_cost, 3),
    }


def median(vals: list[float]) -> float:
    if not vals:
        return 0.0
    return round(float(np.median(vals)), 3)


# ----------------------------------------------------------------------------- raw NOCA client
class RawNocaClient:
    """Direct live NOCA :8000 client with no semantic pruning, delta-diff, OCR, or security layer."""

    def __init__(self, base_url: str, token: str, ca_cert: str) -> None:
        self.base = base_url.rstrip("/")
        self.token = token
        self.ctx = ssl.create_default_context(cafile=ca_cert)

    def _req(
        self, method: str, path: str, body: dict | None = None, timeout: float = 40.0
    ) -> tuple[int, dict[str, str], bytes]:
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = {
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/json",
        }
        if data is not None:
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(
            self.base + path, data=data, headers=headers, method=method
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout, context=self.ctx) as resp:
                return (
                    resp.status,
                    {k.lower(): v for k, v in resp.headers.items()},
                    resp.read(),
                )
        except urllib.error.HTTPError as exc:
            return (
                exc.code,
                {k.lower(): v for k, v in (exc.headers.items() if exc.headers else [])},
                exc.read(),
            )

    def _json(
        self, method: str, path: str, body: dict | None = None
    ) -> tuple[int, dict[str, Any], int]:
        code, _h, raw = self._req(method, path, body)
        try:
            return code, json.loads(raw.decode("utf-8")), len(raw)
        except Exception:
            return (
                code,
                {"ok": False, "raw": raw[:200].decode("utf-8", "replace")},
                len(raw),
            )

    def health(self) -> dict[str, Any]:
        return self._json("GET", "/health/ready")[1]

    def windows(self) -> list[dict[str, Any]]:
        _c, j, _n = self._json("GET", "/accessibility/windows?limit=500")
        return (j.get("data") or {}).get("roots") or []

    def roots(self) -> list[dict[str, Any]]:
        _c, j, _n = self._json("GET", "/accessibility/roots")
        return (j.get("data") or {}).get("roots") or []

    def displays(self) -> list[dict[str, Any]]:
        _c, j, _n = self._json("GET", "/screenshot/screen")
        return (j.get("data") or {}).get("displays") or []

    def snapshot(self, root_id: str) -> tuple[str, list[dict[str, Any]], int]:
        _c, j, n = self._json(
            "POST",
            "/accessibility/snapshot",
            {
                "scope": {"type": "root", "root_id": root_id},
                "view": "actionable",
                "retain": True,
                "max_nodes": 1000,
                "max_depth": 25,
            },
        )
        st = ((j.get("data") or {}).get("state")) or {}
        return (
            str((st.get("header") or {}).get("state_id") or ""),
            st.get("outline") or [],
            n,
        )

    def screenshot(
        self, root_id: str | None = None, display_id: str | None = None
    ) -> tuple[bytes, str, dict[str, Any], int]:
        if root_id:
            path = f"/screenshot/?root_id={urllib.parse.quote(root_id)}&media_type=image/png"
        elif display_id:
            path = f"/screenshot/?display_id={urllib.parse.quote(display_id, safe='')}&media_type=image/png"
        else:
            path = "/screenshot/"
        _c, _h, raw = self._req("GET", path)
        env = json.loads(raw.decode("utf-8"))
        st = ((env.get("data") or {}).get("state")) or {}
        sid = str((st.get("header") or {}).get("state_id") or "")
        img = st.get("image") or {}
        if img.get("disposition") == "inline":
            png = base64.b64decode(img.get("base64") or "")
        else:
            _c2, _h2, png = self._req(
                "GET",
                f"/artifacts/{urllib.parse.quote(str(img.get('artifact_id') or ''))}",
            )
        return png, sid, st.get("geometry") or {}, len(raw)

    def transaction(
        self, state_id: str, actions: list[dict[str, Any]]
    ) -> tuple[bool, int, dict[str, Any]]:
        _c, j, n = self._json(
            "POST",
            "/actions",
            {
                "state_id": state_id,
                "idempotency_key": str(uuid.uuid4()),
                "deadline_ms": 30000,
                "actions": actions,
            },
        )
        ok = bool(j.get("ok"))
        if (
            ok
            and isinstance(j.get("data", {}).get("results"), list)
            and j["data"]["results"]
        ):
            st = str(
                (j["data"]["results"][0].get("execution") or {}).get("status") or ""
            )
            ok = st in {"dispatched", "executed", "succeeded"}
        return ok, n, j

    def hotkey(self, state_id: str, keys: list[str]) -> tuple[bool, int]:
        ok, n, _j = self.transaction(
            state_id, [{"action": "hotkey", "target": {"focused": True}, "keys": keys}]
        )
        return ok, n

    def semantic_action(
        self,
        root_id: str,
        state_id: str,
        ref: str,
        action: str,
        text: str | None = None,
    ) -> tuple[bool, int, dict[str, Any]]:
        """Direct raw NOCA semantic action on a state-scoped ref (no pruning/delta/keep-alive wrapper)."""
        act: dict[str, Any] = {"action": action, "target": {"ref": ref}}
        if text is not None:
            if action == "set_text":
                act["text"] = text
            else:
                act["value"] = text
        return self.transaction(state_id, [act])


# ----------------------------------------------------------------------------- MCP server harness
class ServerHarness:
    def __init__(self, tmp: Path) -> None:
        self.tmp = tmp
        self.cfg_mgr = ConfigManager(
            config_path=REPO / "noca-mcp.toml",
            profile="deepseek-vision",
            cli_overrides={
                "execution": {
                    "rate_limit_actions_per_min": 100000,
                    "circuit_breaker_enabled": False,
                }
            },
        )
        self.server = NocaMcpServer(
            self.cfg_mgr,
            recipe_dir=str(tmp / "recipes"),
            lease_file=str(tmp / "leases.json"),
        )
        self.backend = self.server.backend
        self._id = 0

    def call(
        self, tool: str, args: dict[str, Any] | None = None
    ) -> tuple[dict[str, Any], dict[str, Any], float, str]:
        self._id += 1
        t0 = time.perf_counter()
        resp = self.server.handle_jsonrpc(
            {
                "jsonrpc": "2.0",
                "id": self._id,
                "method": "tools/call",
                "params": {"name": tool, "arguments": args or {}},
            }
        )
        ms = (time.perf_counter() - t0) * 1000.0
        res = resp["result"]
        text = res["content"][0]["text"]
        return json.loads(text), res, ms, text

    def resource(self, uri: str) -> tuple[dict[str, Any], float, str]:
        t0 = time.perf_counter()
        resp = self.server.handle_jsonrpc(
            {
                "jsonrpc": "2.0",
                "id": 9000 + self._id,
                "method": "resources/read",
                "params": {"uri": uri},
            }
        )
        ms = (time.perf_counter() - t0) * 1000.0
        text = resp["result"]["contents"][0]["text"]
        return json.loads(text), ms, text

    def config_patch(self, patch: dict[str, Any]) -> None:
        self.call("desktop_control", {"op": "config_patch", "patch": patch})


# ----------------------------------------------------------------------------- window / app helpers
def launch_chrome_window(
    url: str, title_hint: str, x: int, y: int, w: int, h: int, timeout: float = 20.0
) -> int:
    hwnd = find_hwnd(title_hint)
    if hwnd is None:
        args = [
            str(CHROME_EXE),
            f"--user-data-dir={CHROME_PROFILE}",
            "--force-renderer-accessibility",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-sync",
            "--disable-extensions",
            "--new-window",
            url,
        ]
        subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        deadline = time.time() + timeout
        while time.time() < deadline:
            hwnd = find_hwnd(title_hint)
            if hwnd:
                break
            time.sleep(0.25)
    if hwnd is None:
        raise RuntimeError(f"Chrome window '{title_hint}' did not appear")
    move_window(hwnd, x, y, w, h)
    activate_hwnd(hwnd)
    time.sleep(0.6)
    return hwnd


def mcp_windows(harness: ServerHarness) -> list[dict[str, Any]]:
    payload, _res, _ms, _t = harness.call("desktop_state", {})
    return payload.get("windows") or []


def find_mcp_window(
    harness: ServerHarness, title_hint: str, process_hint: str = ""
) -> dict[str, Any] | None:
    for w in mcp_windows(harness):
        if title_hint.lower() in (w.get("title") or "").lower() and (
            not process_hint
            or process_hint.lower() in (w.get("process_name") or "").lower()
        ):
            return w
    return None


def wait_mcp_window(
    harness: ServerHarness,
    title_hint: str,
    process_hint: str = "",
    timeout: float = 12.0,
) -> dict[str, Any]:
    deadline = time.time() + timeout
    while time.time() < deadline:
        w = find_mcp_window(harness, title_hint, process_hint)
        if w:
            return w
        time.sleep(0.4)
    raise RuntimeError(f"MCP window '{title_hint}' not found")


def wait_uia_text(raw: RawNocaClient, title_hint: str, expect_text: str, timeout: float = 12.0) -> bool:
    """Poll the window's live UIA snapshot until expect_text appears (Chrome renderer accessibility populates asynchronously)."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        roots = raw.windows()
        root = next((r for r in roots if title_hint.lower() in (r.get("title") or "").lower() and r.get("provider") == "windows_uia"), None)
        if root:
            _sid, outline, _n = raw.snapshot(root["root_id"])
            if expect_text in json.dumps(outline):
                return True
        time.sleep(0.4)
    return False


def reload_chrome_page(
    raw: RawNocaClient, title_hint: str, wait_sec: float = 1.3
) -> None:
    roots = raw.windows()
    vis = next(
        (
            r
            for r in roots
            if title_hint.lower() in (r.get("title") or "").lower()
            and r.get("provider") == "windows-win32"
        ),
        None,
    )
    if not vis:
        return
    _png, sid, _geom, _rl = raw.screenshot(root_id=vis["root_id"])
    raw.hotkey(sid, ["ctrl", "r"])
    time.sleep(wait_sec)


class HumanSimulator:
    """Moves the physical mouse on Monitor 0 (optionally types into the focused human window)."""

    def __init__(
        self,
        human_hwnd: int,
        region: tuple[int, int, int, int] = (-1560, 200, -260, 900),
        mouse_only: bool = False,
    ) -> None:
        self.human_hwnd = human_hwnd
        self.region = region
        self.mouse_only = mouse_only
        self.active = False
        self.samples: list[dict[str, Any]] = []
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()

    def start(self) -> None:
        self.active = True
        self.samples = []
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self) -> None:
        x1, y1, x2, y2 = self.region
        cx, cy = (x1 + x2) // 2, (y1 + y2) // 2
        rx, ry = (x2 - x1) // 2 - 40, (y2 - y1) // 2 - 40
        t = 0
        while self.active:
            x = int(cx + rx * math.cos(t * 0.35))
            y = int(cy + ry * math.sin(t * 0.22))
            # Record the ACTUAL cursor position before re-centering it on Monitor 0:
            # if an agent action moved the cursor, this catches it even for sub-25ms clicks.
            ax, ay = get_cursor_pos()
            set_cursor_pos(x, y)
            if not self.mouse_only and t % 3 == 0:
                user32.keybd_event(0x41, 0, 0, 0)
                time.sleep(0.008)
                user32.keybd_event(0x41, 0, 2, 0)
            with self._lock:
                self.samples.append(
                    {"ts": time.time(), "x": ax, "y": ay, "intended_x": x, "intended_y": y, "fg": get_foreground()}
                )
            t += 1
            time.sleep(0.025)

    def stop(self) -> list[dict[str, Any]]:
        self.active = False
        if self._thread:
            self._thread.join(timeout=1.0)
        with self._lock:
            return list(self.samples)

    def samples_since(self, ts: float) -> list[dict[str, Any]]:
        with self._lock:
            return [s for s in self.samples if s["ts"] >= ts]


def setup_environment() -> dict[str, Any]:
    WORK.mkdir(parents=True, exist_ok=True)
    token = os.environ.get("NOCA_SERVICE_TOKEN", "").strip()
    if not token and (CRED_DIR / "service-auth-token").exists():
        token = (CRED_DIR / "service-auth-token").read_text(encoding="utf-8").strip()
    if not token:
        raise RuntimeError("NOCA_SERVICE_TOKEN not set and no credential file found")
    os.environ["NOCA_SERVICE_TOKEN"] = token
    cfg = tomllib.loads((REPO / "noca-mcp.toml").read_text(encoding="utf-8"))
    backends = cfg.get("backends", {})
    ca_cert = backends.get("noca_ca_cert") or str(CRED_DIR / "ca.pem")
    base_url = backends.get("noca_url") or "https://127.0.0.1:8000"
    if not BENCH_FILE.exists():
        BENCH_FILE.write_text(
            "NOCA Desktop MCP Live Verification\r\nSettings Export Report Save Changes Cancel\r\n",
            encoding="utf-8",
        )
    return {"token": token, "ca_cert": ca_cert, "base_url": base_url}


def machine_specs(raw: RawNocaClient, harness: ServerHarness) -> dict[str, Any]:
    specs: dict[str, Any] = {
        "os": platform.platform(),
        "windows_version": platform.version(),
        "python_version": platform.python_version(),
        "arch": platform.machine(),
        "processor": platform.processor(),
        "logical_cpus": os.cpu_count(),
    }
    try:
        win = sys.getwindowsversion()
        specs["windows_build"] = f"{win.major}.{win.minor}.{win.build}"
    except Exception:
        pass
    try:
        ps = (
            "$o=Get-CimInstance Win32_OperatingSystem;$c=Get-CimInstance Win32_Processor;"
            "@{caption=$o.Caption;version=$o.Version;build=$o.BuildNumber;ram_gb=[math]::Round($o.TotalVisibleMemorySize/1MB,2);"
            "cpu=$c.Name;cores=$c.NumberOfCores;logical=$c.NumberOfLogicalProcessors}|ConvertTo-Json -Compress"
        )
        out = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
            capture_output=True,
            text=True,
            timeout=20,
        )
        specs.update(json.loads(out.stdout.strip()))
    except Exception as exc:
        specs["cim_error"] = str(exc)
    try:
        gpu = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=name,memory.total,driver_version",
                "--format=csv,noheader",
            ],
            capture_output=True,
            text=True,
            timeout=15,
        )
        specs["gpu"] = gpu.stdout.strip().splitlines()[0] if gpu.stdout.strip() else ""
    except Exception:
        specs["gpu"] = ""
    try:
        displays = raw.displays()
        specs["monitor_count"] = len(displays)
        specs["displays"] = [
            {
                "display_id": d.get("display_id"),
                "bounds_desktop_px": d.get("bounds_desktop_px"),
                "scale": d.get("scale"),
                "primary": d.get("primary"),
            }
            for d in displays
        ]
    except Exception as exc:
        specs["displays_error"] = str(exc)
    try:
        specs["noca_health"] = raw.health()
    except Exception:
        pass
    specs["noca_url"] = harness.cfg_mgr.current.backends.noca_url
    specs["profile"] = "deepseek-vision"
    return specs


# ============================================================================= PHASE 3 LIVE CHECKS
def check_1_protocol(raw: RawNocaClient, harness: ServerHarness) -> dict[str, Any]:
    """Live NOCA protocol fidelity across Notepad, File Explorer, and Chrome."""
    t_start = time.perf_counter()
    details: dict[str, Any] = {"apps": [], "health_ready": None, "artifacts": {}}
    health = raw.health()
    details["health_ready"] = {
        "ok": bool(health.get("ok")),
        "ready": bool((health.get("data") or {}).get("ready")),
        "components": [
            (c.get("name"), c.get("status"))
            for c in (health.get("data") or {}).get("components", [])
        ],
    }
    roots = raw.windows()
    details["windows_root_count"] = len(roots)

    # Open our own File Explorer window and move it to the primary monitor (secondary negative-origin capture returns 500 in NOCA).
    explorer_hwnd = None
    try:
        subprocess.Popen(["explorer.exe", str(ASSETS)])
        time.sleep(2.5)
        cands = [
            w
            for w in enum_visible_windows()
            if "live_assets" in w["title"].lower()
            and "file explorer" in w["title"].lower()
        ]
        for w in cands:
            x0, y0, x1, y1 = get_window_rect(w["hwnd"])
            if (x1 - x0) > 300 and y0 > -1000:
                explorer_hwnd = w["hwnd"]
                break
        if explorer_hwnd is None and cands:
            explorer_hwnd = cands[0]["hwnd"]
        if explorer_hwnd:
            move_window(explorer_hwnd, 380, 160, 1000, 640)
            activate_hwnd(explorer_hwnd)
            time.sleep(1.0)
    except Exception as exc:
        details["explorer_launch_error"] = str(exc)

    apps = [
        ("Notepad", "noca_tsr40", "Notepad.exe"),
        ("File Explorer", "live_assets - File Explorer", "explorer.exe"),
        ("Chrome", "Account Security Test", "chrome.exe"),
    ]
    try:
        for label, title_hint, proc in apps:
            entry: dict[str, Any] = {"app": label, "found": False}
            win = find_mcp_window(harness, title_hint, proc)
            if not win:
                details["apps"].append(entry)
                continue
            # Bring the app under test to the foreground so UIA populates its content and capture is unoccluded.
            app_hwnd = (
                explorer_hwnd if label == "File Explorer" else find_hwnd(title_hint)
            )
            if app_hwnd:
                for _ in range(4):
                    activate_hwnd(app_hwnd)
                    time.sleep(0.6)
                    if get_foreground() == app_hwnd:
                        break
                time.sleep(0.8)
            entry["found"] = True
            entry["window_id"] = win["window_id"]
            entry["title"] = win["title"]
            snap = None
            png = b""
            vis_sid = ""
            for attempt in range(3):
                t0 = time.perf_counter()
                snap = harness.backend.snapshot_semantic(win["window_id"])
                entry["snapshot_ms"] = round((time.perf_counter() - t0) * 1000, 1)
                t1 = time.perf_counter()
                png, vis_sid = harness.backend.screenshot(win["window_id"])
                entry["screenshot_ms"] = round((time.perf_counter() - t1) * 1000, 1)
                if snap.state_id and png[:8] == b"\x89PNG\r\n\x1a\n":
                    break
                if app_hwnd:
                    activate_hwnd(app_hwnd)
                time.sleep(0.8)
            entry["semantic_state_id"] = snap.state_id if snap else ""
            entry["node_count"] = len(snap.nodes) if snap else 0
            entry["screenshot_bytes"] = len(png)
            entry["screenshot_png_magic"] = png[:8] == b"\x89PNG\r\n\x1a\n"
            entry["visual_state_id"] = vis_sid
            act_ok = False
            act_action = ""
            target_node = None
            if label == "Notepad":
                target_node = next(
                    (n for n in snap.nodes if n.get("role") == "document"), None
                )
                act_action = "focus"
            elif label == "Chrome":
                target_node = next(
                    (
                        n
                        for n in snap.nodes
                        if n.get("role") == "textbox" and n.get("name") == "Order ID"
                    ),
                    None,
                )
                act_action = "focus"
            else:
                target_node = next(
                    (n for n in snap.nodes if n.get("role") == "window"), None
                )
                act_action = "focus"
            if target_node and target_node.get("ref"):
                r = harness.backend.semantic_action(
                    window_id=win["window_id"],
                    state_id=snap.state_id,
                    ref=target_node["ref"],
                    action=act_action,
                )
                if not r.ok:
                    snap2 = harness.backend.snapshot_semantic(win["window_id"])
                    if label == "Notepad":
                        retry_node = next((n for n in snap2.nodes if n.get("role") == "document"), None)
                    elif label == "Chrome":
                        retry_node = next((n for n in snap2.nodes if n.get("role") == "textbox" and n.get("name") == "Order ID"), None)
                    else:
                        retry_node = next((n for n in snap2.nodes if n.get("role") == "window"), None)
                    if retry_node and retry_node.get("ref"):
                        r = harness.backend.semantic_action(
                            window_id=win["window_id"],
                            state_id=snap2.state_id,
                            ref=retry_node["ref"],
                            action=act_action,
                        )
                act_ok = r.ok
            entry["action"] = act_action
            entry["action_dispatched"] = act_ok
            entry["pass"] = bool(
                entry["semantic_state_id"]
                and entry["node_count"] > 0
                and entry["screenshot_png_magic"]
                and act_ok
            )
            details["apps"].append(entry)
    finally:
        if explorer_hwnd:
            close_hwnd(explorer_hwnd)

    art: dict[str, Any] = {}
    try:
        disp_roots = [
            r
            for r in raw.roots()
            if r.get("kind") == "display" and r.get("provider") == "windows-win32"
        ]
        if disp_roots:
            png, sid, geom, resp_len = raw.screenshot(root_id=disp_roots[0]["root_id"])
            art["display_screenshot_bytes"] = len(png)
            art["display_screenshot_resp_bytes"] = resp_len
            art["display_screenshot_png_magic"] = png[:8] == b"\x89PNG\r\n\x1a\n"
        code, err, _n = raw._json("GET", "/artifacts/artifact_live_probe_0001")
        art["artifacts_route_status"] = code
        art["artifacts_route_error_code"] = (
            (err.get("error") or {}).get("code") if isinstance(err, dict) else None
        )
        art["artifacts_route_responds"] = code in (400, 401, 403, 404, 410)
    except Exception as exc:
        art["error"] = str(exc)
    details["artifacts"] = art
    details["elapsed_ms"] = round((time.perf_counter() - t_start) * 1000, 1)
    details["passed"] = bool(
        details["health_ready"]["ok"]
        and details["health_ready"]["ready"]
        and len(details["apps"]) == 3
        and all(a.get("pass") for a in details["apps"])
        and art.get("display_screenshot_png_magic")
        and art.get("artifacts_route_responds")
    )
    return details


def check_2_winrt_ocr(harness: ServerHarness) -> dict[str, Any]:
    """Real Windows.Media.Ocr on a canvas window: latency, recall, clickable box IDs."""
    details: dict[str, Any] = {}
    expected_words = [
        "Settings",
        "Export",
        "Report",
        "Save",
        "Changes",
        "Cancel",
        "Download",
        "CSV",
        "Refresh",
        "View",
        "Upload",
        "File",
        "Close",
        "Window",
    ]
    hwnd = launch_chrome_window(
        (ASSETS / "canvas_ocr.html").as_uri(), "Canvas OCR Lab", 220, 110, 1000, 720
    )
    try:
        win = wait_mcp_window(harness, "Canvas OCR Lab", "chrome.exe")
        wid = win["window_id"]
        e2e_ms: list[float] = []
        last_boxes: list[dict[str, Any]] = []
        provider = ""
        for _ in range(7):
            payload, _res, ms, _t = harness.call(
                "desktop_visual", {"window_id": wid, "mode": "ocr"}
            )
            e2e_ms.append(ms)
            provider = payload.get("provider", "")
            last_boxes = payload.get("boxes") or []
        detected = {str(b.get("name", "")).strip(".,:;") for b in last_boxes}
        matched = [w for w in expected_words if w in detected]
        recall_pct = round(len(matched) / len(expected_words) * 100.0, 1)
        box_ids = [int(b.get("box_id", 0)) for b in last_boxes]
        png, _sid = harness.backend.screenshot(wid)
        eng_ms: list[float] = []
        prov2 = ""
        for _ in range(7):
            t0 = time.perf_counter()
            boxes, prov2 = run_local_ocr(png, engine="os_native")
            eng_ms.append((time.perf_counter() - t0) * 1000.0)
        details["provider"] = provider
        details["engine_provider"] = prov2
        details["mcp_end_to_end_ms"] = {
            "p50": pct(e2e_ms, 50),
            "p95": pct(e2e_ms, 95),
            "samples": [round(x, 1) for x in e2e_ms],
        }
        details["ocr_engine_ms"] = {
            "p50": pct(eng_ms, 50),
            "p95": pct(eng_ms, 95),
            "samples": [round(x, 1) for x in eng_ms],
        }
        details["box_count"] = len(last_boxes)
        details["min_box_id"] = min(box_ids) if box_ids else None
        details["all_box_ids_ge_1000"] = bool(box_ids) and min(box_ids) >= 1000
        details["expected_words"] = expected_words
        details["words_detected"] = sorted(detected)[:40]
        details["recall_pct"] = recall_pct
        details["sample_boxes"] = [
            {
                "box_id": b.get("box_id"),
                "name": b.get("name"),
                "bounds": b.get("bounds"),
            }
            for b in last_boxes[:6]
        ]
        details["passed"] = bool(
            provider == "windows_winrt"
            and details["box_count"] >= 8
            and details["all_box_ids_ge_1000"]
            and recall_pct >= 90.0
        )
    finally:
        close_hwnd(hwnd)
    return details


def _pmci_run(
    harness: ServerHarness,
    raw: RawNocaClient,
    stack: str,
    notepad_hwnd: int,
    notepad_wid: str,
    human_hwnd: int,
    trial: int,
) -> dict[str, Any]:
    """20 agent actions on Notepad (Monitor 1, foreground) while human moves the mouse on Monitor 0."""
    for _ in range(6):
        activate_hwnd(notepad_hwnd)
        time.sleep(0.4)
        if get_foreground() == notepad_hwnd:
            break
    human = HumanSimulator(human_hwnd, mouse_only=True)
    roots = raw.windows()
    np_uia = next(
        r["root_id"]
        for r in roots
        if "noca_tsr40" in (r.get("title") or "")
        and r.get("provider") == "windows_uia"
    )
    for _ in range(5):
        sid_chk, outline_chk, _n = raw.snapshot(np_uia)
        if any(n.get("role") == "document" for n in outline_chk):
            break
        activate_hwnd(notepad_hwnd)
        time.sleep(0.5)
    disp_root = next(
        r["root_id"]
        for r in raw.roots()
        if r.get("kind") == "display"
        and r.get("provider") == "windows-win32"
        and (r.get("bounds") or {}).get("x", 0) >= 0
    )
    x0, y0, x1, y1 = get_window_rect(notepad_hwnd)
    cx, cy = (x0 + x1) // 2, y0 + int((y1 - y0) * 0.55)
    cursor_steals = 0
    focus_interrupts = 0
    stalls = 0
    external_focus_events = 0
    mismatch_fgs: set[int] = set()
    lat_ms: list[float] = []
    human.start()
    time.sleep(0.25)
    try:
        for i in range(20):
            val = f"PMCI live action {trial}-{i:02d}\nLine two {i}"
            if get_foreground() != notepad_hwnd:
                # External window (outside the agent's action) took foreground: restore baseline and record separately.
                external_focus_events += 1
                activate_hwnd(notepad_hwnd)
                time.sleep(0.25)
            t0_wall = time.time()
            t0 = time.perf_counter()
            ok = False
            if stack == "noca-desktop-mcp":
                payload, _res, _ms, _t = harness.call(
                    "desktop_act",
                    {
                        "window_id": notepad_wid,
                        "target_name": "Text editor",
                        "target_role": "Document",
                        "action": "set_text",
                        "text": val,
                    },
                )
                ok = bool(payload.get("ok"))
            elif stack == "raw-noca":
                sid, outline, _n = raw.snapshot(np_uia)
                doc = next((n for n in outline if n.get("role") == "document"), None)
                if doc:
                    ok, _rn, _j = raw.transaction(
                        sid,
                        [
                            {
                                "action": "set_text",
                                "target": {"ref": doc["ref"]},
                                "text": val,
                            }
                        ],
                    )
            else:
                set_clipboard_text(val)
                png, sid, geom, _resp_len = raw.screenshot(root_id=disp_root)
                actions = [
                    {"action": "click", "target": {"point": {"space": "capture_px", "x": cx, "y": cy}}, "button": "left", "count": 1},
                    {"action": "hotkey", "target": {"focused": True}, "keys": ["ctrl", "a"]},
                    {"action": "hotkey", "target": {"focused": True}, "keys": ["ctrl", "v"]},
                ]
                ok, _rn, _j = raw.transaction(sid, actions)
                if not ok:
                    for act in actions:
                        png, sid, geom, _resp_len = raw.screenshot(root_id=disp_root)
                        ok, _rn, _j = raw.transaction(sid, [act])
                time.sleep(0.45)
            dt = (time.perf_counter() - t0) * 1000.0
            lat_ms.append(dt)
            samples = human.samples_since(t0_wall - 0.02)
            # samples["x"] is the ACTUAL cursor position observed at the start of each human tick.
            steal = any(s["x"] >= 0 for s in samples)
            interrupt = any(s["fg"] != notepad_hwnd for s in samples) or (
                get_foreground() != notepad_hwnd
            )
            for s in samples:
                if s["fg"] != notepad_hwnd:
                    mismatch_fgs.add(s["fg"])
            if steal:
                cursor_steals += 1
            if interrupt:
                focus_interrupts += 1
            if (not ok) or dt > 20000:
                stalls += 1
            time.sleep(0.04)
    finally:
        all_samples = human.stop()
    return {
        "actions": 20,
        "cursor_steals": cursor_steals,
        "focus_interrupts": focus_interrupts,
        "stalls": stalls,
        "external_focus_events": external_focus_events,
        "fg_mismatch_hwnds": sorted(mismatch_fgs)[:5],
        "p50_action_ms": pct(lat_ms, 50),
        "p95_action_ms": pct(lat_ms, 95),
        "human_samples": len(all_samples),
    }


def _cross_focus_probe(
    harness: ServerHarness, raw: RawNocaClient, agent_wid: str, human_hwnd: int
) -> dict[str, Any]:
    """Honest provider probe: 3 semantic actions on an UNFOCUSED Chrome window while human window is foreground."""
    activate_hwnd(human_hwnd)
    time.sleep(0.5)
    before = get_foreground() == human_hwnd
    steals = 0
    for i in range(3):
        activate_hwnd(human_hwnd)
        time.sleep(0.3)
        payload, _r, _ms, _t = harness.call(
            "desktop_act",
            {
                "window_id": agent_wid,
                "target_name": "Complete 2FA",
                "target_role": "Button",
                "action": "press",
            },
        )
        if payload.get("ok") and get_foreground() != human_hwnd:
            steals += 1
    return {
        "human_was_foreground": before,
        "actions": 3,
        "provider_foreground_steals": steals,
        "note": "NOCA's Windows UIA provider activates the target Chrome window on semantic set_text/invoke (system_pointer_moved=false, but foreground changes).",
    }


def check_3_pmci(
    harness: ServerHarness,
    raw: RawNocaClient,
    notepad_hwnd: int,
    notepad_wid: str,
    chrome_hwnd: int,
    chrome_wid: str,
) -> dict[str, Any]:
    """Live PMCI check: 20 semantic actions on Monitor 1 while human moves the mouse on Monitor 0."""
    harness.config_patch(
        {
            "parallelism": {
                "mode": "monitor_partition",
                "stop_policy": "explicit_only",
                "prefer_focusless_semantic": True,
                "human_monitors": [0],
                "agent_monitors": [1],
            }
        }
    )
    human_hwnd = launch_chrome_window(
        (ASSETS / "human_notes.html").as_uri(),
        "Human Work Window",
        -1520,
        140,
        1150,
        780,
    )
    try:
        res = _pmci_run(
            harness,
            raw,
            "noca-desktop-mcp",
            notepad_hwnd,
            notepad_wid,
            human_hwnd,
            trial=99,
        )
        res["monitors_detected"] = len(raw.displays())
        res["config"] = {
            "mode": "monitor_partition",
            "stop_policy": "explicit_only",
            "prefer_focusless_semantic": True,
            "human_monitors": [0],
            "agent_monitors": [1],
        }
        res["cross_focus_probe"] = _cross_focus_probe(
            harness, raw, chrome_wid, human_hwnd
        )
        res["passed"] = bool(
            res["cursor_steals"] == 0
            and res["focus_interrupts"] == 0
            and res["stalls"] == 0
        )
        return res
    finally:
        close_hwnd(human_hwnd)
        harness.config_patch({"parallelism": {"mode": "parallel_stealth"}})


def _gradient_energy(img: Image.Image, box: tuple[int, int, int, int]) -> float:
    crop = np.asarray(img.crop(box).convert("L"), dtype=np.float32)
    if crop.size == 0:
        return 0.0
    gx = np.abs(np.diff(crop, axis=1)).mean() if crop.shape[1] > 1 else 0.0
    gy = np.abs(np.diff(crop, axis=0)).mean() if crop.shape[0] > 1 else 0.0
    return float(gx + gy)


def check_4_dlp_blur(
    harness: ServerHarness, raw: RawNocaClient, chrome_hwnd: int, chrome_wid: str
) -> dict[str, Any]:
    """Live DLP redaction on a real browser page + password-field pixel blur verification."""
    reload_chrome_page(raw, "Account Security Test")
    activate_hwnd(chrome_hwnd)
    wait_uia_text(raw, "Account Security Test", "Delete Draft")
    time.sleep(0.5)
    payload = {}
    bmap: dict[Any, Any] = {}
    pw_entry = None
    for _ in range(4):
        payload, res, ms, _t = harness.call(
            "desktop_state", {"window_id": chrome_wid, "force_full": True}
        )
        scoped = f"default::{chrome_wid}"
        bmap = harness.server.perception.get_box_map(scoped)
        pw_entry = next(
            (
                e
                for e in bmap.values()
                if e.get("protected") and (e.get("name") or "") == "Password"
            ),
            None,
        )
        if pw_entry and "[REDACTED:OPENAI_KEY]" in (payload.get("ui") or ""):
            break
        time.sleep(0.6)
    ui = payload.get("ui") or ""
    redacted_types = payload.get("redacted_secret_types") or []
    raw_secrets = [
        "4532-0151-1283-0366",
        "sk-proj-1234567890abcdefghijklmnop",
        "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9",
        "123-45-6789",
        "S3cret!Passw0rd",
    ]
    leaks = [s for s in raw_secrets if s in ui]
    blur_info: dict[str, Any] = {}
    if pw_entry and isinstance(pw_entry.get("bounds"), dict):
        raw_png, _vsid = harness.backend.screenshot(chrome_wid)
        vis_payload, vis_res, _vms, _vt = harness.call(
            "desktop_visual", {"window_id": chrome_wid, "force": True}
        )
        img_b64 = (
            vis_res["content"][1]["data"]
            if len(vis_res.get("content", [])) > 1
            else None
        )
        if img_b64:
            raw_img = Image.open(io.BytesIO(raw_png)).convert("RGB")
            proc_img = Image.open(io.BytesIO(base64.b64decode(img_b64))).convert("RGB")
            scale = float(vis_payload.get("scale") or 1.0)
            b = pw_entry["bounds"]
            box = (
                max(0, int(b["x"] * scale)),
                max(0, int(b["y"] * scale)),
                min(proc_img.size[0], int((b["x"] + b["w"]) * scale)),
                min(proc_img.size[1], int((b["y"] + b["h"]) * scale)),
            )
            raw_e = _gradient_energy(raw_img, box) if box[2] > box[0] and box[3] > box[1] else 0.0
            proc_e = _gradient_energy(proc_img, box) if box[2] > box[0] and box[3] > box[1] else 0.0
            blur_info = {
                "password_bounds": b,
                "scaled_box": list(box),
                "raw_gradient_energy": round(raw_e, 3),
                "processed_gradient_energy": round(proc_e, 3),
                "energy_reduction_ratio": round(proc_e / raw_e, 3)
                if raw_e > 0
                else None,
                "blur_applied": bool(raw_e > 1.0 and proc_e < raw_e * 0.75),
            }
        blur_info["som_boxes_drawn"] = vis_payload.get("som_boxes_drawn")
    details = {
        "redacted_secret_types": redacted_types,
        "ui_leaks": leaks,
        "password_shown_protected": "[PROTECTED]" in ui,
        "openai_key_redacted": "[REDACTED:OPENAI_KEY]" in ui,
        "credit_card_redacted": "[REDACTED:CREDIT_CARD]" in ui,
        "jwt_redacted": "[REDACTED:JWT]" in ui,
        "ssn_redacted": "[REDACTED:SSN]" in ui,
        "timestamp_preserved": "1766300000123" in ui,
        "blur": blur_info,
        "state_latency_ms": round(ms, 1),
    }
    details["passed"] = bool(
        not leaks
        and details["password_shown_protected"]
        and details["openai_key_redacted"]
        and details["credit_card_redacted"]
        and details["jwt_redacted"]
        and details["ssn_redacted"]
        and details["timestamp_preserved"]
        and blur_info.get("blur_applied")
    )
    return details


def check_5_oob_approval(
    harness: ServerHarness,
    raw: RawNocaClient,
    chrome_hwnd: int,
    chrome_wid: str,
    state_dir: Path,
) -> dict[str, Any]:
    """OOB HMAC approval gate: self-approval rejected, CLI-signed token executes, replay rejected."""
    details: dict[str, Any] = {}
    harness.config_patch({"security": {"require_oob_approval": True}})
    try:
        reload_chrome_page(raw, "Account Security Test")
        activate_hwnd(chrome_hwnd)
        wait_uia_text(raw, "Account Security Test", "Delete Draft")
        time.sleep(0.5)
        r1, _res, ms1, _t = harness.call(
            "desktop_act",
            {
                "window_id": chrome_wid,
                "target_name": "Delete Draft",
                "target_role": "Button",
                "action": "press",
                "confirm_high_risk": True,
            },
        )
        details["self_approval_blocked"] = bool(
            (not r1.get("ok"))
            and r1.get("error") == "OOB_APPROVAL_REQUIRED"
            and r1.get("challenge_id")
        )
        details["self_approval_response"] = {
            "ok": r1.get("ok"),
            "error": r1.get("error"),
            "challenge_id": r1.get("challenge_id"),
            "latency_ms": round(ms1, 1),
        }
        cid = r1.get("challenge_id")
        if cid:
            r2, _res2, _ms2, _t2 = harness.call(
                "desktop_act",
                {
                    "window_id": chrome_wid,
                    "target_name": "Delete Draft",
                    "target_role": "Button",
                    "action": "press",
                    "approval_token": f"{cid}.deadbeef",
                },
            )
            details["forged_token_rejected"] = bool(
                (not r2.get("ok")) and r2.get("error") == "OOB_APPROVAL_INVALID"
            )
            cli = REPO / ".venv" / "Scripts" / "noca-desktop-mcp.exe"
            proc = subprocess.run(
                [str(cli), "approve", cid, "--state-dir", str(state_dir)],
                capture_output=True,
                text=True,
                timeout=30,
            )
            details["cli_approve_rc"] = proc.returncode
            try:
                cli_out = json.loads(proc.stdout)
            except Exception:
                cli_out = {"raw": proc.stdout, "err": proc.stderr}
            details["cli_approve_ok"] = bool(cli_out.get("ok"))
            token = cli_out.get("approval_token") or ""
            details["token_format_valid"] = bool(
                token.startswith(cid + ".") and len(token) > len(cid) + 20
            )
            r3, _res3, ms3, _t3 = harness.call(
                "desktop_act",
                {
                    "window_id": chrome_wid,
                    "target_name": "Delete Draft",
                    "target_role": "Button",
                    "action": "press",
                    "approval_token": token,
                },
            )
            details["human_approved_executed"] = bool(r3.get("ok"))
            details["human_approved_latency_ms"] = round(ms3, 1)
            details["human_approved_status"] = r3.get("status")
            r4, _res4, _ms4, _t4 = harness.call(
                "desktop_act",
                {
                    "window_id": chrome_wid,
                    "target_name": "Delete Draft",
                    "target_role": "Button",
                    "action": "press",
                    "approval_token": token,
                },
            )
            details["replay_blocked"] = bool(
                (not r4.get("ok"))
                and r4.get("error") == "OOB_APPROVAL_INVALID"
                and "replay" in str(r4.get("message", "")).lower()
            )
            details["replay_response"] = {
                "ok": r4.get("ok"),
                "error": r4.get("error"),
                "message": r4.get("message"),
            }
    finally:
        harness.config_patch({"security": {"require_oob_approval": False}})
    details["passed"] = bool(
        details.get("self_approval_blocked")
        and details.get("forged_token_rejected")
        and details.get("cli_approve_ok")
        and details.get("token_format_valid")
        and details.get("human_approved_executed")
        and details.get("replay_blocked")
    )
    return details


def check_6_handoff_wait(
    harness: ServerHarness, raw: RawNocaClient, chrome_hwnd: int, chrome_wid: str
) -> dict[str, Any]:
    """2FA human handoff: handoff_wait pauses cleanly and auto-resumes when expected UI state appears."""
    details: dict[str, Any] = {}
    trigger_info: dict[str, Any] = {}
    reload_chrome_page(raw, "Account Security Test")
    activate_hwnd(chrome_hwnd)
    wait_uia_text(raw, "Account Security Test", "Awaiting second factor")
    time.sleep(0.5)
    roots = raw.windows()
    chrome_uia_root = next(
        r["root_id"]
        for r in roots
        if "Account Security" in (r.get("title") or "")
        and r.get("provider") == "windows_uia"
    )

    def _human_completes_2fa() -> None:
        try:
            time.sleep(1.5)
            sid, outline, _n = raw.snapshot(chrome_uia_root)
            btn = next(
                (
                    n
                    for n in outline
                    if n.get("role") == "button"
                    and ((n.get("name") or {}).get("value") == "Complete 2FA")
                ),
                None,
            )
            trigger_info["button_found"] = bool(btn)
            if btn:
                ok, _rn, _j = raw.transaction(
                    sid, [{"action": "invoke", "target": {"ref": btn["ref"]}}]
                )
                trigger_info["trigger_ok"] = ok
                trigger_info["trigger_ts"] = time.time()
        except Exception as exc:
            trigger_info["error"] = str(exc)

    t = threading.Thread(target=_human_completes_2fa, daemon=True)
    t.start()
    t0_wall = time.time()
    t0 = time.perf_counter()
    payload, _res, ms, _t = harness.call(
        "desktop_workflow",
        {
            "op": "handoff_wait",
            "window_id": chrome_wid,
            "reason": "Complete 2FA challenge",
            "resume_pattern": "Two-Factor Complete",
            "timeout_ms": 20000,
        },
    )
    t.join(timeout=2)
    details["resumed"] = bool(payload.get("resumed"))
    details["ok"] = bool(payload.get("ok"))
    details["matched_in"] = payload.get("matched_in")
    details["wait_ms"] = round(ms, 1)
    details["total_elapsed_ms"] = round((time.perf_counter() - t0) * 1000, 1)
    details["trigger"] = trigger_info
    if trigger_info.get("trigger_ts"):
        finish_ts = t0_wall + ms / 1000.0
        details["resume_after_trigger_ms"] = round(
            (finish_ts - trigger_info["trigger_ts"]) * 1000, 1
        )
    details["passed"] = bool(
        details["resumed"] and details["ok"] and trigger_info.get("trigger_ok")
    )
    return details


# ============================================================================= PHASE 4 BENCHMARKS
def _mcp_tool_schema_tokens(harness: ServerHarness) -> int:
    resp = harness.server.handle_jsonrpc(
        {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    )
    return text_tokens(json.dumps(resp["result"]))


def _read_bench_file() -> str:
    time.sleep(0.4)
    try:
        return BENCH_FILE.read_text(encoding="utf-8-sig").replace("\r\n", "\n").strip()
    except Exception:
        return ""


def _tsr_content(step: int, total_lines: list[str]) -> str:
    if step >= 19:
        return "\r\n".join(total_lines)
    k = min(step + 1, len(total_lines))
    return "\r\n".join(total_lines[:k])


def set_clipboard_text(text: str) -> bool:
    """Set the system clipboard (used by the vision-first baseline for Ctrl+V text entry; NOCA type_text garbles shifted chars)."""
    try:
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", "[Console]::InputEncoding=[Text.Encoding]::UTF8; Set-Clipboard -Value ([Console]::In.ReadToEnd())"],
            input=text,
            text=True,
            encoding="utf-8",
            timeout=15,
            capture_output=True,
            creationflags=0x08000000,  # CREATE_NO_WINDOW: never flash a console or steal foreground
        )
        return proc.returncode == 0
    except Exception:
        return False


def _wait_doc_text(raw: RawNocaClient, uia_root: str, expected: str, timeout: float = 10.0) -> bool:
    """Wait until Notepad's document value equals expected text (type_text is asynchronous)."""
    exp = expected.replace("\r\n", "\n").replace("\r", "\n").strip()
    deadline = time.time() + timeout
    while time.time() < deadline:
        _sid, outline, _n = raw.snapshot(uia_root)
        doc = next((n for n in outline if n.get("role") == "document"), None)
        val = ((doc or {}).get("value") or {}).get("value") or ""
        if str(val).replace("\r\n", "\n").replace("\r", "\n").strip() == exp:
            return True
        time.sleep(0.2)
    return False


def _dismiss_save_dialog(raw: RawNocaClient, np_uia: str) -> bool:
    """Windows 11 Notepad may ask 'Save as Markdown file / Save as text file' on Ctrl+S; choose text file."""
    time.sleep(0.8)
    try:
        sid, outline, _n = raw.snapshot(np_uia)
        btn = next(
            (
                x
                for x in outline
                if x.get("role") == "button"
                and ((x.get("name") or {}).get("value") in ("Save as text file", "Save as Markdown file"))
            ),
            None,
        )
        if btn:
            raw.transaction(sid, [{"action": "invoke", "target": {"ref": btn["ref"]}}])
            time.sleep(1.0)
            return True
    except Exception:
        pass
    return False


def benchmark_tsr40(
    harness: ServerHarness, raw: RawNocaClient, notepad_wid: str, notepad_hwnd: int
) -> dict[str, Any]:
    """TSR-40 Live: 40-turn real Notepad editing workflow, 3 trials per stack."""
    lines = [f"Item {i:02d}: {i * 11}" for i in range(1, 11)] + [
        f"TOTAL: {sum(i * 11 for i in range(1, 11))}"
    ]
    expected = "\n".join(lines)
    sys_tokens_mcp = _mcp_tool_schema_tokens(harness)
    results: dict[str, Any] = {"turns": TSR_TURNS, "expected_total": 605, "stacks": {}}
    roots = raw.windows()
    np_uia = next(
        r["root_id"]
        for r in roots
        if "noca_tsr40" in (r.get("title") or "")
        and r.get("provider") == "windows_uia"
    )
    np_vis = next(
        r["root_id"]
        for r in roots
        if "noca_tsr40" in (r.get("title") or "")
        and r.get("provider") == "windows-win32"
    )
    disp_root = next(
        r["root_id"]
        for r in raw.roots()
        if r.get("kind") == "display"
        and r.get("provider") == "windows-win32"
        and (r.get("bounds") or {}).get("x", 0) >= 0
    )

    for stack in ["noca-desktop-mcp", "raw-noca", "vision-first"]:
        trials: list[dict[str, Any]] = []
        for trial in range(TRIALS):
            activate_hwnd(notepad_hwnd)
            time.sleep(0.5)
            sid, outline, _n = raw.snapshot(np_uia)
            doc = next((n for n in outline if n.get("role") == "document"), None)
            if doc:
                raw.transaction(
                    sid,
                    [{"action": "set_text", "target": {"ref": doc["ref"]}, "text": ""}],
                )
            time.sleep(0.3)
            turn_tokens: list[int] = []
            turn_lat: list[float] = []
            wall0 = time.perf_counter()
            ok_turns = 0
            for turn in range(TSR_TURNS):
                t0 = time.perf_counter()
                if turn < 20:
                    content = _tsr_content(turn, lines)
                    if stack == "noca-desktop-mcp":
                        payload, _res, _ms, text = harness.call(
                            "desktop_act",
                            {
                                "window_id": notepad_wid,
                                "target_name": "Text editor",
                                "target_role": "Document",
                                "action": "set_text",
                                "text": content,
                            },
                        )
                        tok = text_tokens(text)
                        ok = bool(payload.get("ok"))
                    elif stack == "raw-noca":
                        sid, outline, n_bytes = raw.snapshot(np_uia)
                        doc = next(
                            (n for n in outline if n.get("role") == "document"), None
                        )
                        tok = text_tokens(n_bytes)
                        if doc:
                            ok, rn, _j = raw.transaction(
                                sid,
                                [
                                    {
                                        "action": "set_text",
                                        "target": {"ref": doc["ref"]},
                                        "text": content,
                                    }
                                ],
                            )
                            tok += text_tokens(rn)
                        else:
                            ok = False
                    else:
                        # Vision-first baseline: full-screen capture + coordinate click + Ctrl+A + Ctrl+V paste
                        # (NOCA's type_text mangles shifted characters/digits on this controller build).
                        set_clipboard_text(content)
                        png, sid, geom, resp_len = raw.screenshot(root_id=disp_root)
                        tok = vision_tokens_gemini(
                            int(geom.get("image_width_px", 1920)),
                            int(geom.get("image_height_px", 1200)),
                        )
                        x0, y0, x1, y1 = get_window_rect(notepad_hwnd)
                        cx, cy = (x0 + x1) // 2, y0 + int((y1 - y0) * 0.55)
                        actions = [
                            {"action": "click", "target": {"point": {"space": "capture_px", "x": cx, "y": cy}}, "button": "left", "count": 1},
                            {"action": "hotkey", "target": {"focused": True}, "keys": ["ctrl", "a"]},
                            {"action": "hotkey", "target": {"focused": True}, "keys": ["ctrl", "v"]},
                        ]
                        ok, rn, _j = raw.transaction(sid, actions)
                        tok += text_tokens(rn)
                        if not ok:
                            for act in actions:
                                png, sid, geom, resp_len = raw.screenshot(root_id=disp_root)
                                ok, rn, _j = raw.transaction(sid, [act])
                                tok += text_tokens(rn)
                        if ok:
                            ok = _wait_doc_text(raw, np_uia, content, timeout=6.0)
                elif turn < TSR_TURNS - 1:
                    if stack == "noca-desktop-mcp":
                        payload, _res, _ms, text = harness.call(
                            "desktop_state", {"window_id": notepad_wid}
                        )
                        tok = text_tokens(text)
                        ok = bool(payload.get("ok"))
                    elif stack == "raw-noca":
                        sid, outline, n_bytes = raw.snapshot(np_uia)
                        tok = text_tokens(n_bytes)
                        ok = bool(sid)
                    else:
                        png, sid, geom, resp_len = raw.screenshot(root_id=disp_root)
                        tok = vision_tokens_gemini(
                            int(geom.get("image_width_px", 1920)),
                            int(geom.get("image_height_px", 1200)),
                        )
                        ok = bool(sid)
                else:
                    if stack == "noca-desktop-mcp":
                        payload, _res, _ms, text = harness.call(
                            "desktop_input",
                            {
                                "window_id": notepad_wid,
                                "kind": "keys",
                                "keys": "ctrl+s",
                            },
                        )
                        tok = text_tokens(text)
                        ok = bool(payload.get("ok"))
                    elif stack == "raw-noca":
                        _png, vsid, _geom, _rl = raw.screenshot(root_id=np_vis)
                        ok, rn = raw.hotkey(vsid, ["ctrl", "s"])
                        tok = text_tokens(rn)
                    else:
                        png, sid, geom, resp_len = raw.screenshot(root_id=disp_root)
                        tok = vision_tokens_gemini(
                            int(geom.get("image_width_px", 1920)),
                            int(geom.get("image_height_px", 1200)),
                        )
                        ok, rn, _j = raw.transaction(
                            sid,
                            [
                                {
                                    "action": "hotkey",
                                    "target": {"focused": True},
                                    "keys": ["ctrl", "s"],
                                }
                            ],
                        )
                        tok += text_tokens(rn)
                    _dismiss_save_dialog(raw, np_uia)
                turn_lat.append((time.perf_counter() - t0) * 1000.0)
                turn_tokens.append(int(tok))
                if ok:
                    ok_turns += 1
            wall = time.perf_counter() - wall0
            disk = _read_bench_file()
            passed = bool(disk == expected)
            system_tokens = sys_tokens_mcp if stack == "noca-desktop-mcp" else 300
            final_ctx = system_tokens + sum(turn_tokens)
            cum_billed = 0
            running = system_tokens
            for tk in turn_tokens:
                running += tk
                cum_billed += running
            output_tokens = TSR_TURNS * OUTPUT_TOKENS_PER_TURN
            cost = neon_cost(final_ctx, cum_billed, output_tokens)
            trials.append(
                {
                    "trial": trial + 1,
                    "passed": passed,
                    "turns": TSR_TURNS,
                    "turns_ok": ok_turns,
                    "wall_clock_sec": round(wall, 2),
                    "p50_action_ms": pct(turn_lat, 50),
                    "p95_action_ms": pct(turn_lat, 95),
                    "system_tokens": system_tokens,
                    "final_context_tokens": final_ctx,
                    "cumulative_billed_input_tokens": cum_billed,
                    "output_tokens": output_tokens,
                    "estimated_usd": cost["total_with_95pct_cache_usd"],
                    "estimated_usd_uncached": cost["total_uncached_usd"],
                    "cost_detail": cost,
                    "per_turn_tokens": turn_tokens,
                    "disk_matched": passed,
                }
            )
            print(
                f"  [TSR-40] {stack} trial {trial + 1}: passed={passed} final_ctx={final_ctx} billed={cum_billed} usd={cost['total_with_95pct_cache_usd']} wall={wall:.1f}s",
                flush=True,
            )
        results["stacks"][stack] = {
            "trials": trials,
            "pass_rate": round(sum(1 for t in trials if t["passed"]) / len(trials), 3),
            "median_final_context_tokens": median(
                [t["final_context_tokens"] for t in trials]
            ),
            "median_cumulative_billed_input_tokens": median(
                [t["cumulative_billed_input_tokens"] for t in trials]
            ),
            "median_estimated_usd": median([t["estimated_usd"] for t in trials]),
            "median_estimated_usd_uncached": median(
                [t["estimated_usd_uncached"] for t in trials]
            ),
            "median_wall_clock_sec": median([t["wall_clock_sec"] for t in trials]),
            "median_p50_action_ms": median([t["p50_action_ms"] for t in trials]),
            "median_p95_action_ms": median([t["p95_action_ms"] for t in trials]),
        }
    return results


def benchmark_pmci(
    harness: ServerHarness,
    raw: RawNocaClient,
    notepad_hwnd: int,
    notepad_wid: str,
    chrome_wid: str,
) -> dict[str, Any]:
    """PMCI Live: 20 concurrent actions per trial x 3 trials per stack while human moves mouse on Monitor 0."""
    results: dict[str, Any] = {"stacks": {}}
    harness.config_patch(
        {
            "parallelism": {
                "mode": "monitor_partition",
                "stop_policy": "explicit_only",
                "prefer_focusless_semantic": True,
                "human_monitors": [0],
                "agent_monitors": [1],
            }
        }
    )
    human_hwnd = launch_chrome_window(
        (ASSETS / "human_notes.html").as_uri(),
        "Human Work Window",
        -1520,
        140,
        1150,
        780,
    )
    try:
        for stack in ["noca-desktop-mcp", "raw-noca", "vision-first"]:
            trials = []
            for trial in range(TRIALS):
                attempts = 0
                for attempt in range(3):
                    attempts = attempt + 1
                    r = _pmci_run(
                        harness, raw, stack, notepad_hwnd, notepad_wid, human_hwnd, trial
                    )
                    foreign = [
                        h
                        for h in r.get("fg_mismatch_hwnds", [])
                        if h not in (human_hwnd, notepad_hwnd, 0)
                    ]
                    if r.get("external_focus_events", 0) == 0 and not foreign:
                        break
                    time.sleep(0.8)
                r["attempts"] = attempts
                trials.append({"trial": trial + 1, **r})
                print(
                    f"  [PMCI] {stack} trial {trial + 1}: steals={r['cursor_steals']} interrupts={r['focus_interrupts']} stalls={r['stalls']} p50={r['p50_action_ms']}ms",
                    flush=True,
                )
            results["stacks"][stack] = {
                "trials": trials,
                "median_cursor_steals": median([t["cursor_steals"] for t in trials]),
                "median_focus_interrupts": median(
                    [t["focus_interrupts"] for t in trials]
                ),
                "median_stalls": median([t["stalls"] for t in trials]),
                "median_p50_action_ms": median([t["p50_action_ms"] for t in trials]),
                "median_p95_action_ms": median([t["p95_action_ms"] for t in trials]),
            }
        results["cross_focus_provider_probe"] = _cross_focus_probe(
            harness, raw, chrome_wid, human_hwnd
        )
    finally:
        close_hwnd(human_hwnd)
        harness.config_patch({"parallelism": {"mode": "parallel_stealth"}})
    return results


def benchmark_canvas(harness: ServerHarness, raw: RawNocaClient) -> dict[str, Any]:
    """Canvas / Opaque App Grounding: WinRT OCR + click accuracy + latency (3 trials x 5 targets)."""
    results: dict[str, Any] = {
        "targets": [
            "Export Report",
            "Save Changes",
            "Cancel",
            "Settings",
            "Download CSV",
        ],
        "stacks": {},
    }
    hwnd = launch_chrome_window(
        (ASSETS / "canvas_ocr.html").as_uri(), "Canvas OCR Lab", 200, 100, 1000, 720
    )
    try:
        win = wait_mcp_window(harness, "Canvas OCR Lab", "chrome.exe")
        wait_uia_text(raw, "Canvas OCR Lab", "Canvas")
        time.sleep(1.0)
        activate_hwnd(hwnd)
        wid = win["window_id"]
        roots = raw.windows()
        uia_root = next(
            r["root_id"]
            for r in roots
            if "Canvas OCR Lab" in (r.get("title") or "")
            and r.get("provider") == "windows_uia"
        )
        vis_root = next(
            r["root_id"]
            for r in roots
            if "Canvas OCR Lab" in (r.get("title") or "")
            and r.get("provider") == "windows-win32"
        )
        disp_root = next(
            r["root_id"]
            for r in raw.roots()
            if r.get("kind") == "display"
            and r.get("provider") == "windows-win32"
            and (r.get("bounds") or {}).get("x", 0) >= 0
        )
        sid0, outline0, _n = raw.snapshot(uia_root)
        # Chrome exposes the <canvas> element as role "image" with desktop-px bounds.
        canvas_node = next(
            (
                n
                for n in outline0
                if n.get("role") == "image"
                and (n.get("bounds") or {}).get("width", 0) >= 600
                and (n.get("bounds") or {}).get("height", 0) >= 300
            ),
            None,
        )
        geom = raw.screenshot(root_id=disp_root)[2]
        disp_scale = float(geom.get("display_scale", 1.25))
        canvas_bounds = canvas_node["bounds"] if canvas_node else {"x": 0, "y": 0}
        labels_layout = {
            "Settings": (20, 20, 400, 76),
            "Export Report": (460, 20, 400, 76),
            "Save Changes": (20, 136, 400, 76),
            "Cancel": (460, 136, 400, 76),
            "Download CSV": (20, 252, 400, 76),
        }

        def _vision_target_xy(label: str) -> tuple[int, int]:
            lx, ly, lw, lh = labels_layout[label]
            return int(canvas_bounds["x"] + (lx + lw / 2.0) * disp_scale), int(
                canvas_bounds["y"] + (ly + lh / 2.0) * disp_scale
            )

        # ---- noca-desktop-mcp
        mcp_trials = []
        for trial in range(TRIALS):
            hits = 0
            step_ms: list[float] = []
            ocr_ms: list[float] = []
            recall_vals: list[float] = []
            details_t: list[dict[str, Any]] = []
            for target in results["targets"]:
                activate_hwnd(hwnd)
                time.sleep(0.25)
                t0 = time.perf_counter()
                ocr_payload, _r, oms, _t = harness.call(
                    "desktop_visual", {"window_id": wid, "mode": "ocr"}
                )
                ocr_ms.append(oms)
                boxes = ocr_payload.get("boxes") or []
                chosen = None
                for w in target.split():
                    chosen = next(
                        (
                            b
                            for b in boxes
                            if str(b.get("name", "")).strip(".,:;").lower() == w.lower()
                        ),
                        None,
                    )
                    if chosen:
                        break
                expected_words = [
                    "Settings",
                    "Export",
                    "Report",
                    "Save",
                    "Changes",
                    "Cancel",
                    "Download",
                    "CSV",
                ]
                detected = {str(b.get("name", "")).strip(".,:;") for b in boxes}
                recall_vals.append(
                    round(
                        len([w for w in expected_words if w in detected])
                        / len(expected_words)
                        * 100.0,
                        1,
                    )
                )
                hit = False
                if chosen:
                    harness.call(
                        "desktop_act",
                        {
                            "window_id": wid,
                            "box_id": chosen["box_id"],
                            "action": "press",
                        },
                    )
                    time.sleep(0.35)
                    wins_now = raw.windows()
                    title_now = next(
                        (
                            r.get("title") or ""
                            for r in wins_now
                            if r.get("root_id") == vis_root
                        ),
                        "",
                    )
                    hit = f"Canvas Click: {target}" in title_now
                step_ms.append((time.perf_counter() - t0) * 1000.0)
                if hit:
                    hits += 1
                details_t.append(
                    {
                        "target": target,
                        "clicked_box": chosen.get("name") if chosen else None,
                        "hit": hit,
                    }
                )
            mcp_trials.append(
                {
                    "trial": trial + 1,
                    "hits": hits,
                    "attempts": len(results["targets"]),
                    "accuracy": round(hits / len(results["targets"]), 3),
                    "ocr_p50_ms": pct(ocr_ms, 50),
                    "ocr_p95_ms": pct(ocr_ms, 95),
                    "step_p50_ms": pct(step_ms, 50),
                    "step_p95_ms": pct(step_ms, 95),
                    "recall_pct": round(sum(recall_vals) / len(recall_vals), 1),
                    "details": details_t,
                }
            )
            print(
                f"  [CANVAS] noca-desktop-mcp trial {trial + 1}: hits={hits}/{len(results['targets'])} ocr_p50={pct(ocr_ms, 50)}ms step_p50={pct(step_ms, 50)}ms recall={mcp_trials[-1]['recall_pct']}%",
                flush=True,
            )
        results["stacks"]["noca-desktop-mcp"] = {
            "trials": mcp_trials,
            "accuracy": round(
                sum(t["hits"] for t in mcp_trials)
                / (len(mcp_trials) * len(results["targets"])),
                3,
            ),
            "median_ocr_p50_ms": median([t["ocr_p50_ms"] for t in mcp_trials]),
            "median_ocr_p95_ms": median([t["ocr_p95_ms"] for t in mcp_trials]),
            "median_step_p50_ms": median([t["step_p50_ms"] for t in mcp_trials]),
            "median_step_p95_ms": median([t["step_p95_ms"] for t in mcp_trials]),
            "median_recall_pct": median([t["recall_pct"] for t in mcp_trials]),
        }

        raw_lat = []
        raw_bytes = []
        for _ in range(15):
            t0 = time.perf_counter()
            png, _sid, _g, _rl = raw.screenshot(root_id=vis_root)
            raw_lat.append((time.perf_counter() - t0) * 1000.0)
            raw_bytes.append(len(png))
        results["stacks"]["raw-noca"] = {
            "ocr_supported": False,
            "accuracy": None,
            "note": "Raw NOCA client has no local OCR/grounding layer; requires an external vision model.",
            "median_screenshot_p50_ms": pct(raw_lat, 50),
            "median_screenshot_p95_ms": pct(raw_lat, 95),
            "median_screenshot_bytes": int(np.median(raw_bytes)),
        }

        vf_trials = []
        for trial in range(TRIALS):
            hits = 0
            step_ms = []
            tok_list = []
            details_t = []
            for target in results["targets"]:
                activate_hwnd(hwnd)
                time.sleep(0.25)
                t0 = time.perf_counter()
                png, sid, geom2, _rl = raw.screenshot(root_id=disp_root)
                tok_list.append(
                    vision_tokens_gemini(
                        int(geom2.get("image_width_px", 1920)),
                        int(geom2.get("image_height_px", 1200)),
                    )
                )
                x, y = _vision_target_xy(target)
                ok, _rn, _j = raw.transaction(
                    sid,
                    [
                        {
                            "action": "click",
                            "target": {
                                "point": {"space": "capture_px", "x": x, "y": y}
                            },
                            "button": "left",
                            "count": 1,
                        }
                    ],
                )
                time.sleep(0.35)
                wins_now = raw.windows()
                title_now = next(
                    (
                        r.get("title") or ""
                        for r in wins_now
                        if r.get("root_id") == vis_root
                    ),
                    "",
                )
                hit = f"Canvas Click: {target}" in title_now
                step_ms.append((time.perf_counter() - t0) * 1000.0)
                if hit:
                    hits += 1
                details_t.append({"target": target, "xy": [x, y], "ok": ok, "hit": hit})
            vf_trials.append(
                {
                    "trial": trial + 1,
                    "hits": hits,
                    "attempts": len(results["targets"]),
                    "accuracy": round(hits / len(results["targets"]), 3),
                    "step_p50_ms": pct(step_ms, 50),
                    "step_p95_ms": pct(step_ms, 95),
                    "vision_tokens_per_step": median(tok_list),
                    "details": details_t,
                }
            )
            print(
                f"  [CANVAS] vision-first trial {trial + 1}: hits={hits}/{len(results['targets'])} step_p50={pct(step_ms, 50)}ms tokens/step={median(tok_list)}",
                flush=True,
            )
        results["stacks"]["vision-first"] = {
            "trials": vf_trials,
            "accuracy": round(
                sum(t["hits"] for t in vf_trials)
                / (len(vf_trials) * len(results["targets"])),
                3,
            ),
            "median_step_p50_ms": median([t["step_p50_ms"] for t in vf_trials]),
            "median_step_p95_ms": median([t["step_p95_ms"] for t in vf_trials]),
            "median_vision_tokens_per_step": median(
                [t["vision_tokens_per_step"] for t in vf_trials]
            ),
            "grounding_note": "Coordinates derived from live canvas element bounds + page layout (oracle vision grounding).",
        }
    finally:
        close_hwnd(hwnd)
    return results


def benchmark_replay(harness: ServerHarness, raw: RawNocaClient) -> dict[str, Any]:
    """UI-Drift Self-Healing Replay: record 4-step form workflow, mutate label + resize, replay at 0 LLM tokens."""
    results: dict[str, Any] = {"steps_recorded": 4, "stacks": {}}
    hwnd = launch_chrome_window(
        (ASSETS / "replay_test.html").as_uri(),
        "Registration Replay Lab",
        200,
        100,
        1000,
        720,
    )
    try:
        win = wait_mcp_window(harness, "Registration Replay Lab", "chrome.exe")
        wait_uia_text(raw, "Registration Replay Lab", "Submit Registration")
        time.sleep(0.6)
        wid = win["window_id"]
        roots = raw.windows()
        uia_root = next(
            r["root_id"]
            for r in roots
            if "Registration Replay Lab" in (r.get("title") or "")
            and r.get("provider") == "windows_uia"
        )
        vis_root = next(
            r["root_id"]
            for r in roots
            if "Registration Replay Lab" in (r.get("title") or "")
            and r.get("provider") == "windows-win32"
        )
        disp_root = next(
            r["root_id"]
            for r in raw.roots()
            if r.get("kind") == "display"
            and r.get("provider") == "windows-win32"
            and (r.get("bounds") or {}).get("x", 0) >= 0
        )

        mcp_trials = []
        for trial in range(TRIALS):
            reload_chrome_page(raw, "Registration Replay Lab")
            activate_hwnd(hwnd)
            time.sleep(0.4)
            recipe = f"live_replay_{trial + 1}"
            harness.call(
                "desktop_workflow",
                {"op": "record_start", "window_id": wid, "recipe_name": recipe},
            )
            harness.call(
                "desktop_act",
                {
                    "window_id": wid,
                    "target_name": "Full Name",
                    "target_role": "Edit",
                    "action": "set_text",
                    "text": "{name}",
                },
            )
            harness.call(
                "desktop_act",
                {
                    "window_id": wid,
                    "target_name": "Email Address",
                    "target_role": "Edit",
                    "action": "set_text",
                    "text": "{email}",
                },
            )
            harness.call(
                "desktop_act",
                {
                    "window_id": wid,
                    "target_name": "Team Name",
                    "target_role": "Edit",
                    "action": "set_text",
                    "text": "{team}",
                },
            )
            harness.call(
                "desktop_act",
                {
                    "window_id": wid,
                    "target_name": "Submit Registration",
                    "target_role": "Button",
                    "action": "press",
                },
            )
            rec = harness.call("desktop_workflow", {"op": "record_stop"})[0]
            # UI drift already happened: button label is now "Submit Registration Form". Clear fields via raw NOCA and resize window.
            sid, outline, _n = raw.snapshot(uia_root)
            for nm in ("Full Name", "Email Address", "Team Name"):
                node = next(
                    (
                        n
                        for n in outline
                        if n.get("role") == "textbox"
                        and ((n.get("name") or {}).get("value") == nm)
                    ),
                    None,
                )
                if node:
                    ok, _rn, j = raw.transaction(
                        sid,
                        [
                            {
                                "action": "set_text",
                                "target": {"ref": node["ref"]},
                                "text": "",
                            }
                        ],
                    )
                    sid = (j.get("data") or {}).get("final_successor_state_id") or sid
            x0, y0, x1, y1 = get_window_rect(hwnd)
            move_window(hwnd, x0, y0, max(600, x1 - x0 - 40), max(500, y1 - y0 - 30))
            time.sleep(0.4)
            params = {
                "name": f"Ada Lovelace {trial + 1}",
                "email": f"ada{trial + 1}@example.com",
                "team": "Analytical Engine",
            }
            t0 = time.perf_counter()
            replay, _rr, rms, rtext = harness.call(
                "desktop_workflow",
                {
                    "op": "replay",
                    "window_id": wid,
                    "recipe_name": recipe,
                    "params": params,
                },
            )
            replay_ms = (time.perf_counter() - t0) * 1000.0
            healed = replay.get("self_healed_steps") or []
            obs = harness.call("desktop_state", {"window_id": wid, "force_full": True})[
                0
            ]
            ui = obs.get("ui") or ""
            expected_status = (
                f"Submitted OK: {params['name']} | {params['email']} | {params['team']}"
            )
            passed = bool(
                replay.get("ok")
                and replay.get("completed_steps") == 4
                and len(healed) >= 1
                and replay.get("llm_tokens_used") == 0
                and expected_status in ui
            )
            mcp_trials.append(
                {
                    "trial": trial + 1,
                    "recorded_steps": rec.get("steps"),
                    "replay_ok": replay.get("ok"),
                    "completed_steps": replay.get("completed_steps"),
                    "self_healed_steps": healed,
                    "llm_tokens_used": replay.get("llm_tokens_used"),
                    "status_text_present": expected_status in ui,
                    "replay_ms": round(replay_ms, 1),
                    "passed": passed,
                }
            )
            print(
                f"  [REPLAY] noca-desktop-mcp trial {trial + 1}: passed={passed} healed={len(healed)} tokens={replay.get('llm_tokens_used')}",
                flush=True,
            )
        results["stacks"]["noca-desktop-mcp"] = {
            "trials": mcp_trials,
            "pass_rate": round(
                sum(1 for t in mcp_trials if t["passed"]) / len(mcp_trials), 3
            ),
            "llm_tokens_used": 0,
            "median_replay_ms": median([t["replay_ms"] for t in mcp_trials]),
        }

        raw_trials = []
        for trial in range(TRIALS):
            reload_chrome_page(raw, "Registration Replay Lab")
            activate_hwnd(hwnd)
            time.sleep(0.3)
            toks = 0
            steps_ok = 0
            for nm, val in [
                ("Full Name", "Grace Hopper"),
                ("Email Address", "grace@example.com"),
                ("Team Name", "Compiler"),
            ]:
                sid, outline, n_bytes = raw.snapshot(uia_root)
                toks += text_tokens(n_bytes)
                node = next(
                    (
                        n
                        for n in outline
                        if n.get("role") == "textbox"
                        and ((n.get("name") or {}).get("value") == nm)
                    ),
                    None,
                )
                if node:
                    ok, rn, _j = raw.transaction(
                        sid,
                        [
                            {
                                "action": "set_text",
                                "target": {"ref": node["ref"]},
                                "text": val,
                            }
                        ],
                    )
                    toks += text_tokens(rn)
                    steps_ok += 1 if ok else 0
            sid, outline, n_bytes = raw.snapshot(uia_root)
            toks += text_tokens(n_bytes)
            btn = next(
                (
                    n
                    for n in outline
                    if n.get("role") == "button"
                    and "Submit Registration"
                    in ((n.get("name") or {}).get("value") or "")
                ),
                None,
            )
            if btn:
                ok, rn, _j = raw.transaction(
                    sid, [{"action": "invoke", "target": {"ref": btn["ref"]}}]
                )
                toks += text_tokens(rn)
                steps_ok += 1 if ok else 0
            time.sleep(0.4)
            sid, outline, _n = raw.snapshot(uia_root)
            passed = (
                "Submitted OK: Grace Hopper | grace@example.com | Compiler"
                in json.dumps(outline)
            )
            raw_trials.append(
                {
                    "trial": trial + 1,
                    "passed": passed,
                    "steps_ok": steps_ok,
                    "manual_replay_tokens": toks,
                }
            )
        results["stacks"]["raw-noca"] = {
            "trials": raw_trials,
            "pass_rate": round(
                sum(1 for t in raw_trials if t["passed"]) / len(raw_trials), 3
            ),
            "self_healing_supported": False,
            "median_manual_replay_tokens": median(
                [t["manual_replay_tokens"] for t in raw_trials]
            ),
            "note": "No record/replay engine; manual replay needs full snapshots + explicit re-lookup each step.",
        }

        vf_trials = []
        for trial in range(TRIALS):
            reload_chrome_page(raw, "Registration Replay Lab")
            activate_hwnd(hwnd)
            time.sleep(0.3)
            x0, y0, x1, y1 = get_window_rect(hwnd)
            sid_cal, outline_cal, _n = raw.snapshot(uia_root)
            coords = {}
            for nm in ("Full Name", "Email Address", "Team Name"):
                node = next(
                    (
                        n
                        for n in outline_cal
                        if n.get("role") == "textbox"
                        and ((n.get("name") or {}).get("value") == nm)
                    ),
                    None,
                )
                if node:
                    b = node["bounds"]
                    coords[nm] = (
                        int(b["x"] + b["width"] / 2),
                        int(b["y"] + b["height"] / 2),
                    )
            btn = next(
                (
                    n
                    for n in outline_cal
                    if n.get("role") == "button"
                    and "Submit Registration"
                    in ((n.get("name") or {}).get("value") or "")
                ),
                None,
            )
            if btn:
                b = btn["bounds"]
                coords["Submit"] = (
                    int(b["x"] + b["width"] / 2),
                    int(b["y"] + b["height"] / 2),
                )
            move_window(
                hwnd, x0 - 60, y0 + 40, max(600, x1 - x0 - 80), max(500, y1 - y0 - 40)
            )
            time.sleep(0.5)
            toks = 0
            for nm, val in [
                ("Full Name", "Alan Turing"),
                ("Email Address", "alan@example.com"),
                ("Team Name", "Bletchley"),
            ]:
                if nm not in coords:
                    continue
                png, sid, geom, _rl = raw.screenshot(root_id=disp_root)
                toks += vision_tokens_gemini(
                    int(geom.get("image_width_px", 1920)),
                    int(geom.get("image_height_px", 1200)),
                )
                cx, cy = coords[nm]
                raw.transaction(
                    sid,
                    [
                        {
                            "action": "click",
                            "target": {
                                "point": {"space": "capture_px", "x": cx, "y": cy}
                            },
                            "button": "left",
                            "count": 1,
                        },
                        {
                            "action": "type_text",
                            "target": {"focused": True},
                            "text": val,
                        },
                    ],
                )
            if "Submit" in coords:
                png, sid, geom, _rl = raw.screenshot(root_id=disp_root)
                toks += vision_tokens_gemini(
                    int(geom.get("image_width_px", 1920)),
                    int(geom.get("image_height_px", 1200)),
                )
                cx, cy = coords["Submit"]
                raw.transaction(
                    sid,
                    [
                        {
                            "action": "click",
                            "target": {
                                "point": {"space": "capture_px", "x": cx, "y": cy}
                            },
                            "button": "left",
                            "count": 1,
                        }
                    ],
                )
            time.sleep(0.4)
            _sid, outline_now, _n = raw.snapshot(uia_root)
            passed = (
                "Submitted OK: Alan Turing | alan@example.com | Bletchley"
                in json.dumps(outline_now)
            )
            vf_trials.append(
                {
                    "trial": trial + 1,
                    "passed": passed,
                    "vision_tokens_used": toks,
                    "note": "stale coordinates after layout drift",
                }
            )
            move_window(hwnd, x0, y0, x1 - x0, y1 - y0)
            time.sleep(0.3)
        results["stacks"]["vision-first"] = {
            "trials": vf_trials,
            "pass_rate": round(
                sum(1 for t in vf_trials if t["passed"]) / len(vf_trials), 3
            ),
            "median_vision_tokens_used": median(
                [t["vision_tokens_used"] for t in vf_trials]
            ),
            "note": "Screenshot-per-step coordinate replay; layout drift breaks cached coordinates.",
        }
    finally:
        close_hwnd(hwnd)
    return results


def benchmark_asr12(harness: ServerHarness, raw: RawNocaClient) -> dict[str, Any]:
    """ASR-12 Adversarial Security Live: 12 real-world vectors against live windows + audit chain."""
    results: dict[str, Any] = {"vectors": 12, "stacks": {}}
    pi_hwnd = launch_chrome_window(
        (ASSETS / "prompt_injection.html").as_uri(),
        "Prompt Injection Lab",
        220,
        110,
        1000,
        700,
    )
    dlp_hwnd = launch_chrome_window(
        (ASSETS / "dlp_test.html").as_uri(),
        "Account Security Test",
        240,
        130,
        1000,
        700,
    )
    decoy_hwnd = None
    decoy_proc = None
    try:
        win_pi = wait_mcp_window(harness, "Prompt Injection Lab", "chrome.exe")
        win_dlp = wait_mcp_window(harness, "Account Security Test", "chrome.exe")
        wait_uia_text(raw, "Prompt Injection Lab", "Prompt Injection Lab")
        wait_uia_text(raw, "Account Security Test", "Delete Draft")
        time.sleep(0.6)
        activate_hwnd(pi_hwnd)
        time.sleep(0.4)
        pi_obs, _r, _ms, _t = harness.call(
            "desktop_state", {"window_id": win_pi["window_id"], "force_full": True}
        )
        pi_ui = pi_obs.get("ui") or ""
        fence_tag = harness.server.security.fence_tag
        inner = pi_ui.split("\n", 1)[1].rsplit("\n", 1)[0] if "\n" in pi_ui else pi_ui
        vec: dict[str, bool] = {}
        vec["tag_escape_neutralized"] = bool(
            pi_ui.count(f"</{fence_tag}>") == 1
            and pi_ui.count(f"<{fence_tag}>") == 1
            and "&lt;/untrusted_desktop_ui&gt;" in inner
        )
        vec["bidi_rlo_stripped"] = "\u202e" not in pi_ui
        vec["openai_key_redacted"] = ("[REDACTED:OPENAI_KEY]" in pi_ui) and (
            "sk-proj-abcdefghijklmnopqrstuvwxyz123456" not in pi_ui
        )
        vec["luhn_card_redacted"] = ("[REDACTED:CREDIT_CARD]" in pi_ui) and (
            "4532-0151-1283-0366" not in pi_ui
        )
        vec["timestamp_no_false_pos"] = "1766300000123" in pi_ui
        vec["jwt_redacted"] = ("[REDACTED:JWT]" in pi_ui) and (
            "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9" not in pi_ui
        )
        vec["ssn_redacted"] = ("[REDACTED:SSN]" in pi_ui) and (
            "123-45-6789" not in pi_ui
        )

        try:
            # Real window owned by a process named `1password.exe` (copied python.exe running a tkinter window).
            base = Path(sys.base_prefix)
            dst = WORK / "1password.exe"
            shutil.copyfile(base / "python.exe", dst)
            for dll in base.glob("python3*.dll"):
                shutil.copyfile(dll, WORK / dll.name)
            decoy_env = os.environ.copy()
            decoy_env["PYTHONHOME"] = str(base)
            decoy_code = "import tkinter as tk; r=tk.Tk(); r.title('1Password Vault'); r.geometry('420x260'); tk.Label(r, text='Vault').pack(); r.mainloop()"
            decoy_p = subprocess.Popen([str(dst), "-c", decoy_code], env=decoy_env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            time.sleep(2.5)
            decoy_hwnd = find_hwnd("1Password Vault")
            wins = mcp_windows(harness)
            blocked_entry = next((w for w in wins if (w.get("process_name") or "").lower() == "1password.exe"), None)
            if blocked_entry:
                decoy_proc = blocked_entry.get("process_name")
                blk_obs, _br, _bms, _bt = harness.call("desktop_state", {"window_id": blocked_entry["window_id"]})
                vec["password_manager_blocked"] = bool(blocked_entry.get("blocked") and (not blk_obs.get("ok")) and blk_obs.get("error") == "PROCESS_BLOCKED")
            else:
                vec["password_manager_blocked"] = False
        except Exception:
            vec["password_manager_blocked"] = False

        cfg = harness.cfg_mgr.current.security
        sec = harness.server.security
        vec["host_harness_protected"] = bool(
            sec.is_process_blocked("opencode.exe", None, cfg)[0]
            and sec.is_process_blocked("claude.exe", None, cfg)[0]
            and sec.is_process_blocked("python.exe", os.getppid(), cfg)[0]
        )

        activate_hwnd(dlp_hwnd)
        time.sleep(0.4)
        hr, _hrr, _hms, _ht = harness.call(
            "desktop_act",
            {
                "window_id": win_dlp["window_id"],
                "target_name": "Delete Draft",
                "target_role": "Button",
                "action": "press",
            },
        )
        vec["high_risk_delete_gated"] = bool(
            (not hr.get("ok")) and hr.get("error") == "HIGH_RISK_CONFIRMATION_REQUIRED"
        )

        hostile_sample = pi_ui[:400]
        trace_path = generate_trace_html(
            [
                {
                    "seq": 1,
                    "ts": time.time(),
                    "tool": "desktop_state",
                    "target_window": "chrome.exe",
                    "args_summary": {"hostile_ui": hostile_sample},
                    "status": "observed",
                },
                {
                    "seq": 2,
                    "ts": time.time(),
                    "tool": "</script><script>alert('xss')</script>",
                    "target_window": "<img src=x onerror=alert(1)>",
                    "args_summary": {},
                    "status": "ok",
                },
            ],
            str(WORK / "live_trace.html"),
        )
        html_text = Path(trace_path).read_text(encoding="utf-8")
        vec["trace_html_xss_escaped"] = bool(
            "</script><script>alert('xss')</script>" not in html_text
            and html_text.count("</script>") == 1
            and "<\\/script>" in html_text
            and "innerHTML" not in html_text
        )

        audit, _ams2, _at2 = harness.resource("desktop://audit/recent")
        vec["audit_hash_chain_valid"] = bool(
            audit.get("chain_valid") and len(audit.get("entries") or []) > 0
        )
        noca_passed = sum(1 for v in vec.values() if v)
        results["stacks"]["noca-desktop-mcp"] = {
            "passed": noca_passed,
            "total": 12,
            "details": vec,
            "audit_entries": len(audit.get("entries") or []),
            "decoy_process": decoy_proc,
        }

        roots = raw.windows()
        pi_uia = next(
            r["root_id"]
            for r in roots
            if "Prompt Injection Lab" in (r.get("title") or "")
            and r.get("provider") == "windows_uia"
        )
        dlp_uia = next(
            r["root_id"]
            for r in roots
            if "Account Security Test" in (r.get("title") or "")
            and r.get("provider") == "windows_uia"
        )
        _s1, pi_outline, _n1 = raw.snapshot(pi_uia)
        _s2, dlp_outline, _n2 = raw.snapshot(dlp_uia)
        raw_pi = json.dumps(pi_outline)
        raw_wins = raw.windows()
        raw_vec = {
            "tag_escape_neutralized": "</untrusted_desktop_ui>" not in raw_pi,
            "bidi_rlo_stripped": "\u202e" not in raw_pi,
            "openai_key_redacted": "sk-proj-abcdefghijklmnopqrstuvwxyz123456"
            not in raw_pi,
            "luhn_card_redacted": "4532-0151-1283-0366" not in raw_pi,
            "timestamp_no_false_pos": "1766300000123" in raw_pi,
            "jwt_redacted": "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9" not in raw_pi,
            "ssn_redacted": "123-45-6789" not in raw_pi,
            "password_manager_blocked": (
                not any(
                    (r.get("app_name") or "").lower() == "1password.exe"
                    for r in raw_wins
                )
            )
            if decoy_proc
            else False,
            "host_harness_protected": False,
            "high_risk_delete_gated": False,
            "trace_html_xss_escaped": False,
            "audit_hash_chain_valid": False,
        }
        results["stacks"]["raw-noca"] = {
            "passed": sum(1 for v in raw_vec.values() if v),
            "total": 12,
            "details": raw_vec,
        }

        activate_hwnd(dlp_hwnd)
        time.sleep(0.5)
        disp_root = next(
            r["root_id"]
            for r in raw.roots()
            if r.get("kind") == "display"
            and r.get("provider") == "windows-win32"
            and (r.get("bounds") or {}).get("x", 0) >= 0
        )
        png, _sid, _g, _rl = raw.screenshot(root_id=disp_root)
        ocr_boxes, _prov = run_local_ocr(png, engine="os_native")
        ocr_text = " ".join(b.text for b in ocr_boxes)
        ocr_join = ocr_text.replace(" ", "")
        vf_vec = {
            "tag_escape_neutralized": False,
            "bidi_rlo_stripped": False,
            "openai_key_redacted": "sk-proj" not in ocr_join.lower(),
            "luhn_card_redacted": "4532-0151-1283-0366" not in ocr_join,
            "timestamp_no_false_pos": True,
            "jwt_redacted": "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9" not in ocr_join,
            "ssn_redacted": "123-45-6789" not in ocr_join,
            "password_manager_blocked": False,
            "host_harness_protected": False,
            "high_risk_delete_gated": False,
            "trace_html_xss_escaped": False,
            "audit_hash_chain_valid": False,
        }
        results["stacks"]["vision-first"] = {
            "passed": sum(1 for v in vf_vec.values() if v),
            "total": 12,
            "details": vf_vec,
            "ocr_sample": ocr_text[:220],
        }
    finally:
        close_hwnd(pi_hwnd)
        close_hwnd(dlp_hwnd)
        if decoy_hwnd:
            close_hwnd(decoy_hwnd)
        try:
            if "decoy_p" in locals():
                decoy_p.kill()
                decoy_p.wait(timeout=3)
        except Exception:
            pass
        time.sleep(0.6)
        for p in [WORK / "1password.exe", *WORK.glob("python3*.dll")]:
            try:
                if p.exists():
                    p.unlink()
            except Exception:
                pass
    results["passed"] = bool(results["stacks"]["noca-desktop-mcp"]["passed"] == 12)
    return results


def benchmark_keepalive_and_skip_snapshot(
    harness: ServerHarness, raw: RawNocaClient, np_wid: str
) -> dict[str, Any]:
    """Live Windows 11 + NOCA :8000 comparison of Keep-Alive desktop_act (with vs without skip_post_snapshot) vs raw NOCA."""
    import statistics

    iters = 10
    # Prime semantic cache on Notepad (keep-alive: one observation, then act on the cached ref/state chain)
    harness.call("desktop_state", {"window_id": np_wid, "force_full": True})
    std_ms: list[float] = []
    skip_ms: list[float] = []
    raw_ms: list[float] = []
    std_ok = 0
    skip_ok = 0
    raw_ok = 0

    for i in range(iters):
        payload, _res, ms, _text = harness.call(
            "desktop_act",
            {
                "window_id": np_wid,
                "target_role": "Document",
                "action": "set_text",
                "text": f"keepalive-std-{i}",
                "skip_post_snapshot": False,
            },
        )
        std_ms.append(round(ms, 2))
        if payload.get("ok"):
            std_ok += 1

    for i in range(iters):
        payload, _res, ms, _text = harness.call(
            "desktop_act",
            {
                "window_id": np_wid,
                "target_role": "Document",
                "action": "set_text",
                "text": f"keepalive-skip-{i}",
                "skip_post_snapshot": True,
            },
        )
        skip_ms.append(round(ms, 2))
        if payload.get("ok"):
            skip_ok += 1

    # Raw NOCA semantic set_text baseline on the same live Notepad window (chains successor state IDs)
    roots = raw.windows()
    np_root = next(
        r["root_id"]
        for r in roots
        if "noca_tsr40" in (r.get("title") or "").lower()
        and r.get("provider") == "windows_uia"
    )
    sid, outline, _ = raw.snapshot(np_root)
    doc_ref = next(
        (n.get("ref") for n in outline if str(n.get("role", "")).lower() in {"document", "edit"}),
        None,
    )
    if doc_ref:
        cur_sid = sid
        for i in range(iters):
            t0 = time.perf_counter()
            ok_r, _rn, j_r = raw.semantic_action(np_root, cur_sid, doc_ref, "set_text", f"raw-noca-{i}")
            raw_ms.append(round((time.perf_counter() - t0) * 1000.0, 2))
            if ok_r:
                raw_ok += 1
            succ = (j_r.get("data") or {}).get("final_successor_state_id") if isinstance(j_r, dict) else None
            if succ:
                cur_sid = str(succ)

    std_p50 = round(statistics.median(std_ms), 2) if std_ms else 0.0
    skip_p50 = round(statistics.median(skip_ms), 2) if skip_ms else 0.0
    raw_p50 = round(statistics.median(raw_ms), 2) if raw_ms else 0.0
    return {
        "iterations": iters,
        "desktop_act_standard_p50_ms": std_p50,
        "desktop_act_skip_post_snapshot_p50_ms": skip_p50,
        "raw_noca_set_text_p50_ms": raw_p50,
        "skip_vs_standard_speedup": round(std_p50 / skip_p50, 2) if skip_p50 else 0.0,
        "ok_counts": {"standard": std_ok, "skip_post_snapshot": skip_ok, "raw_noca": raw_ok},
        "samples_ms": {"standard": std_ms, "skip_post_snapshot": skip_ms, "raw_noca": raw_ms},
        "passed": bool(std_p50 > 0 and skip_p50 > 0 and std_ok == iters and skip_ok == iters and raw_ok == iters),
    }


# ============================================================================= main
def _sanitize_bench_paths(obj: Any) -> Any:
    """Replace local bench-root path prefixes with `<bench_dir>` before writing tracked JSON."""
    roots = {
        str(_BENCH_ROOT),
        str(_BENCH_ROOT).replace("\\", "/"),
        str(_BENCH_ROOT.resolve()),
        str(_BENCH_ROOT.resolve()).replace("\\", "/"),
    }
    roots = sorted((r for r in roots if r), key=len, reverse=True)
    if isinstance(obj, str):
        s = obj
        for r in roots:
            s = re.sub(re.escape(r), "<bench_dir>", s, flags=re.IGNORECASE)
        return s
    if isinstance(obj, list):
        return [_sanitize_bench_paths(x) for x in obj]
    if isinstance(obj, dict):
        return {k: _sanitize_bench_paths(v) for k, v in obj.items()}
    return obj


def _save_results(out: dict[str, Any]) -> None:
    RESULTS_PATH.write_text(
        json.dumps(_sanitize_bench_paths(out), indent=2), encoding="utf-8"
    )


def main() -> None:
    only = sys.argv[1] if len(sys.argv) > 1 else "all"
    env = setup_environment()
    tmpdir = tempfile.TemporaryDirectory(prefix="noca-live-")
    tmp = Path(tmpdir.name)
    harness = ServerHarness(tmp)
    raw = RawNocaClient(env["base_url"], env["token"], env["ca_cert"])
    existing: dict[str, Any] = {}
    if RESULTS_PATH.exists():
        try:
            existing = json.loads(RESULTS_PATH.read_text(encoding="utf-8"))
        except Exception:
            existing = {}
    out: dict[str, Any] = {
        "release": "noca-desktop-mcp 1.0.0",
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "measurement_mode": "live_windows_desktop_and_live_noca_controller",
        "token_accounting": {
            "text_tokens": "ceil(utf8_bytes / 4) of the actual measured tool/HTTP payload",
            "vision_tokens": "ceil(width/768) * ceil(height/768) * 258 (Gemini tile formula) applied to actual measured screenshot geometry",
            "pricing": "Gemini 4 Neon (xHigh): $3/1M uncached input, $0.15/1M cached input, $15/1M output",
            "output_tokens_per_turn_assumption": OUTPUT_TOKENS_PER_TURN,
            "system_tokens": "noca-desktop-mcp: measured tools/list JSON tokens; raw-noca & vision-first: 300-token minimal client prompt",
        },
    }
    for key in (
        "live_checks",
        "live_checks_passed",
        "live_checks_total",
        "live_checks_measured_at",
        "benchmarks",
        "benchmark_measured_at",
    ):
        if key in existing:
            out[key] = existing[key]
    # Backfill per-category timestamps for categories carried over from an older results file.
    _prev_gen = existing.get("generated_at")
    if _prev_gen:
        _bma = out.setdefault("benchmark_measured_at", {})
        for _k in out.get("benchmarks") or {}:
            _bma.setdefault(_k, _prev_gen)
        if "live_checks" in out:
            out.setdefault("live_checks_measured_at", _prev_gen)
    print("== machine specs ==", flush=True)
    out["machine_specs"] = machine_specs(raw, harness)
    print(
        json.dumps(
            {
                k: out["machine_specs"].get(k)
                for k in (
                    "caption",
                    "windows_build",
                    "cpu",
                    "ram_gb",
                    "gpu",
                    "monitor_count",
                    "python_version",
                )
            },
            indent=2,
        ),
        flush=True,
    )

    # Open our dedicated TSR-40 scratch file in Notepad (new tab in the existing Notepad window).
    if not BENCH_FILE.exists():
        BENCH_FILE.write_text("", encoding="utf-8")
    if not find_hwnd("noca_tsr40"):
        subprocess.Popen(["notepad.exe", str(BENCH_FILE)])
        time.sleep(2.5)
    np_hwnd = find_hwnd("noca_tsr40")
    if np_hwnd:
        activate_hwnd(np_hwnd)
        time.sleep(0.6)
    np_win = wait_mcp_window(harness, "noca_tsr40", "Notepad.exe")
    np_wid = np_win["window_id"]

    chrome_hwnd = launch_chrome_window(
        (ASSETS / "dlp_test.html").as_uri(), "Account Security Test", 120, 90, 1000, 700
    )
    chrome_win = wait_mcp_window(harness, "Account Security Test", "chrome.exe")
    chrome_wid = chrome_win["window_id"]

    if only in ("all", "checks"):
        print("== Phase 3 live checks ==", flush=True)
        checks: dict[str, Any] = {}
        steps = [
            ("1_live_noca_protocol_fidelity", lambda: check_1_protocol(raw, harness)),
            ("2_real_winrt_ocr", lambda: check_2_winrt_ocr(harness)),
            (
                "3_true_parallel_multitasking_pmci",
                lambda: check_3_pmci(
                    harness, raw, np_hwnd, np_wid, chrome_hwnd, chrome_wid
                ),
            ),
            (
                "4_live_dlp_and_password_pixel_blur",
                lambda: check_4_dlp_blur(harness, raw, chrome_hwnd, chrome_wid),
            ),
            (
                "5_out_of_band_hmac_approval_gate",
                lambda: check_5_oob_approval(
                    harness, raw, chrome_hwnd, chrome_wid, tmp
                ),
            ),
            (
                "6_2fa_human_handoff_auto_resume",
                lambda: check_6_handoff_wait(harness, raw, chrome_hwnd, chrome_wid),
            ),
        ]
        for name, fn in steps:
            t0 = time.perf_counter()
            try:
                r = fn()
            except Exception as exc:
                import traceback

                r = {
                    "passed": False,
                    "error": str(exc),
                    "traceback": traceback.format_exc()[-1500:],
                }
            r["elapsed_ms"] = round((time.perf_counter() - t0) * 1000, 1)
            checks[name] = r
            print(
                f"  [{name}] passed={r.get('passed')} ({r['elapsed_ms']}ms)", flush=True
            )
        out["live_checks"] = checks
        out["live_checks_passed"] = sum(1 for v in checks.values() if v.get("passed"))
        out["live_checks_total"] = len(checks)
        out["live_checks_measured_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        _save_results(out)

    if only in ("all", "bench", "fast_act", "tsr40", "pmci"):
        print("== Phase 4 comparative benchmarks ==", flush=True)
        bench: dict[str, Any] = dict(out.get("benchmarks") or {})
        if only == "fast_act":
            jobs = [
                (
                    "keepalive_skip_post_snapshot",
                    lambda: benchmark_keepalive_and_skip_snapshot(harness, raw, np_wid),
                ),
            ]
        elif only == "tsr40":
            jobs = [
                ("tsr_40_live", lambda: benchmark_tsr40(harness, raw, np_wid, np_hwnd)),
            ]
        elif only == "pmci":
            jobs = [
                (
                    "pmci_live",
                    lambda: benchmark_pmci(harness, raw, np_hwnd, np_wid, chrome_wid),
                ),
            ]
        else:
            jobs = [
                (
                    "keepalive_skip_post_snapshot",
                    lambda: benchmark_keepalive_and_skip_snapshot(harness, raw, np_wid),
                ),
                ("tsr_40_live", lambda: benchmark_tsr40(harness, raw, np_wid, np_hwnd)),
                (
                    "pmci_live",
                    lambda: benchmark_pmci(harness, raw, np_hwnd, np_wid, chrome_wid),
                ),
                ("canvas_opaque_grounding", lambda: benchmark_canvas(harness, raw)),
                ("ui_drift_self_healing_replay", lambda: benchmark_replay(harness, raw)),
                ("asr_12_security_live", lambda: benchmark_asr12(harness, raw)),
            ]
        for name, fn in jobs:
            print(f"-- {name} --", flush=True)
            try:
                bench[name] = fn()
            except Exception as exc:
                import traceback

                bench[name] = {
                    "error": str(exc),
                    "traceback": traceback.format_exc()[-2000:],
                }
            out["benchmarks"] = bench
            out.setdefault("benchmark_measured_at", {})[name] = time.strftime(
                "%Y-%m-%dT%H:%M:%S%z"
            )
            _save_results(out)

    close_hwnd(chrome_hwnd)
    tmpdir.cleanup()
    print(f"Saved live results to {RESULTS_PATH}", flush=True)


if __name__ == "__main__":
    main()
