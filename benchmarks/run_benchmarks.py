"""Reproducible quantitative benchmark & stress harness for noca-desktop-mcp."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
import tracemalloc
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from noca_desktop_mcp.config import ConfigManager
from noca_desktop_mcp.server import NocaMcpServer
from tests.mock_noca_server import start_mock_noca_server


def _pct(vals: list[float], p: float) -> float:
    s = sorted(vals)
    idx = min(len(s) - 1, max(0, int(round((p / 100.0) * (len(s) - 1)))))
    return round(s[idx], 3)


def main() -> None:
    httpd, url, mock_state = start_mock_noca_server()
    os.environ["NOCA_SERVICE_TOKEN"] = mock_state.token
    tmpdir = tempfile.TemporaryDirectory()
    tmp = Path(tmpdir.name)

    cfg_mgr = ConfigManager(
        profile="deepseek-vision",
        cli_overrides={
            "backends": {"noca_url": url},
            "execution": {"rate_limit_actions_per_min": 100000, "circuit_breaker_enabled": False},
        },
    )
    server = NocaMcpServer(cfg_mgr, recipe_dir=str(tmp / "recipes"), lease_file=str(tmp / "leases.json"))

    # 1. Token / Byte Compression Ratio on a realistic 300-node UI tree
    large_nodes = [
        {"depth": i % 6, "role": "Pane", "name": "", "ref": f"pane_{i}", "actions": []}
        if i % 3 == 0
        else {
            "depth": i % 6,
            "role": "Button" if i % 2 == 0 else "Edit",
            "name": f"Control Item {i}",
            "value": f"val_{i}" if i % 2 else None,
            "ref": f"ref_{i}",
            "actions": ["press"] if i % 2 == 0 else ["set_text", "focus"],
            "bounds": {"x": (i * 17) % 1200, "y": (i * 23) % 800, "w": 120, "h": 32},
        }
        for i in range(300)
    ]
    raw_json_bytes = len(json.dumps(large_nodes).encode("utf-8"))
    comp1 = server.perception.compile_tree(
        window_id="bench-win", nodes=large_nodes, p_cfg=cfg_mgr.current.perception, s_cfg=cfg_mgr.current.security, force_full=True
    )
    compact_bytes = len(comp1.compact_text.encode("utf-8"))
    # Mutate 1 single node to measure delta-diff compression
    large_nodes[10]["name"] = "Control Item 10 (Updated)"
    comp2 = server.perception.compile_tree(
        window_id="bench-win", nodes=large_nodes, p_cfg=cfg_mgr.current.perception, s_cfg=cfg_mgr.current.security, force_full=False
    )
    delta_bytes = len(comp2.compact_text.encode("utf-8"))

    # 2. Latency & Peak Heap Memory over live MCP actions
    tracemalloc.start()
    state_lat_ms: list[float] = []
    act_lat_ms: list[float] = []
    vis_full_lat_ms: list[float] = []
    vis_dedup_lat_ms: list[float] = []

    server.handle_jsonrpc({"jsonrpc": "2.0", "id": 0, "method": "tools/call", "params": {"name": "desktop_state", "arguments": {"window_id": "win-editor"}}})

    for i in range(150):
        t0 = time.perf_counter()
        server.handle_jsonrpc({"jsonrpc": "2.0", "id": i, "method": "tools/call", "params": {"name": "desktop_state", "arguments": {"window_id": "win-editor"}}})
        state_lat_ms.append((time.perf_counter() - t0) * 1000.0)

        t1 = time.perf_counter()
        server.handle_jsonrpc({"jsonrpc": "2.0", "id": i, "method": "tools/call", "params": {"name": "desktop_act", "arguments": {"window_id": "win-editor", "box_id": 4, "action": "press"}}})
        act_lat_ms.append((time.perf_counter() - t1) * 1000.0)

    # Full SoM + password-blur render (force=True bypasses dedup)
    for i in range(25):
        t2 = time.perf_counter()
        server.handle_jsonrpc({"jsonrpc": "2.0", "id": i, "method": "tools/call", "params": {"name": "desktop_visual", "arguments": {"window_id": "win-editor", "force": True}}})
        vis_full_lat_ms.append((time.perf_counter() - t2) * 1000.0)

    # Unchanged-frame SHA-256 deduplication hit (0 image bytes)
    for i in range(25):
        t3 = time.perf_counter()
        server.handle_jsonrpc({"jsonrpc": "2.0", "id": i, "method": "tools/call", "params": {"name": "desktop_visual", "arguments": {"window_id": "win-editor"}}})
        vis_dedup_lat_ms.append((time.perf_counter() - t3) * 1000.0)

    curr_mem, peak_mem = tracemalloc.get_traced_memory()
    tracemalloc.stop()

    # 3. Concurrent Streamable HTTP throughput (16 threads, 160 requests)
    mcp_httpd = server.create_http_server(host="127.0.0.1", port=0)
    hport = mcp_httpd.server_address[1]
    ht = threading.Thread(target=mcp_httpd.serve_forever, daemon=True)
    ht.start()
    hbase = f"http://127.0.0.1:{hport}"
    t_http_start = time.perf_counter()
    with ThreadPoolExecutor(max_workers=16) as pool:
        def _req(k: int) -> bool:
            body = json.dumps({"jsonrpc": "2.0", "id": k, "method": "ping"}).encode()
            r = urllib.request.Request(hbase, data=body, method="POST")
            with urllib.request.urlopen(r, timeout=10) as resp:
                return resp.status == 200
        http_ok = sum(pool.map(_req, range(160)))
    http_elapsed = time.perf_counter() - t_http_start
    mcp_httpd.shutdown()
    mcp_httpd.server_close()

    report = {
        "compression_300_nodes": {
            "raw_noca_json_bytes": raw_json_bytes,
            "compact_semantic_ir_bytes": compact_bytes,
            "compact_reduction_pct": round((1.0 - compact_bytes / raw_json_bytes) * 100.0, 2),
            "delta_diff_bytes": delta_bytes,
            "delta_reduction_pct": round((1.0 - delta_bytes / raw_json_bytes) * 100.0, 2),
        },
        "latency_ms": {
            "desktop_state_p50": _pct(state_lat_ms, 50),
            "desktop_state_p95": _pct(state_lat_ms, 95),
            "desktop_state_p99": _pct(state_lat_ms, 99),
            "desktop_act_p50": _pct(act_lat_ms, 50),
            "desktop_act_p95": _pct(act_lat_ms, 95),
            "desktop_act_p99": _pct(act_lat_ms, 99),
            "desktop_visual_full_som_blur_p50": _pct(vis_full_lat_ms, 50),
            "desktop_visual_full_som_blur_p95": _pct(vis_full_lat_ms, 95),
            "desktop_visual_unchanged_dedup_p50": _pct(vis_dedup_lat_ms, 50),
        },
        "memory_mb": {
            "current_heap_mb": round(curr_mem / (1024 * 1024), 3),
            "peak_heap_mb": round(peak_mem / (1024 * 1024), 3),
        },
        "http_concurrency": {
            "requests": 160,
            "succeeded": http_ok,
            "throughput_req_per_sec": round(http_ok / http_elapsed, 1),
        },
    }
    print(json.dumps(report, indent=2))
    httpd.shutdown()
    httpd.server_close()
    tmpdir.cleanup()


if __name__ == "__main__":
    main()
