# `noca-desktop-mcp` 1.0.0 — Live Real-System Verification & Comparative Benchmark Report

**Release identity:** `noca-desktop-mcp` `1.0.0` · **Measured:** 2026-12-21T22:50:58+0530 · **Mode:** live_windows_desktop_and_live_noca_controller

Every number in this report was measured on this Windows machine against the live desktop and a live NVIDIA NOCA Computer Controller (`https://127.0.0.1:8000`). Machine-readable raw outputs: `benchmarks/live_results_windows.json`, `benchmarks/offline_baseline_windows.json`, `benchmarks/live_mcp_smoke_windows.json`; chart: `benchmarks/charts/live_real_system_benchmark.png`.

## 1. System & Environment Provenance

| Item | Measured value |
| --- | --- |
| OS | Microsoft Windows 11 Home Single Language (build 10.0.26300, AMD64) |
| CPU | AMD Ryzen 7 5800H with Radeon Graphics (8 cores / 16 logical) |
| RAM | 13.86 GB |
| GPU | NVIDIA GeForce RTX 3060 Laptop GPU, 6144 MiB, 610.47 |
| Monitors | 2 — [{"display_id": "\\\\.\\DISPLAY1", "bounds_desktop_px": {"x": 0, "y": 0, "width": 1920, "height": 1200}, "scale": 1.25, "primary": true}, {"display_id": "\\\\.\\DISPLAY3", "bounds_desktop_px": {"x": -1680, "y": 86, "width": 1680, "height": 1050}, "scale": 1.0, "primary": false}] |
| Python (venv) | 3.13.12 · `Pillow` + `matplotlib` installed in `.venv` |
| Package | `noca-desktop-mcp 1.0.0` editable install (`pip install -e ".[vision]"`), profile `deepseek-vision` |
| NOCA controller | Official NVIDIA NOCA `v0.0.1` Windows controllers package `noca-controllers-windows-v0.0.1.zip` (SHA-256 `a28ea8b74302e3c8bb3e8ecfc5b8b4ce4b81b47ebcf7926bd1fc136e9c2e03ac`), `computer_controller.exe` on `https://127.0.0.1:8000` with self-signed localhost CA (`noca-mcp.toml: noca_ca_cert`) + bearer token |
| Harness | OpenCode with project-local `opencode.json` (`noca-desktop` MCP server) |

**Environment notes (root causes found while bringing the live system up):**

- The workspace directory inherited a **Low Mandatory Integrity Level** ACL from its parent drive, which prevented `.venv\Scripts\python.exe` from creating `%USERPROFILE%\.noca-mcp` (`WinError 5`). Fixed the workspace label to Medium (`icacls . /setintegritylevel "(OI)(CI)Medium" /T`) **and** hardened `ApprovalGate` to initialize storage lazily with a temp-dir fallback (regression test `test_05_approval_gate_lazy_storage_and_fallback`).
- `pip` hit a file lock in the default cache; installs succeeded cleanly with an isolated `PIP_CACHE_DIR`.
- The NOCA controller was not running and `NOCA_SERVICE_TOKEN` was not set at session start. The official NVIDIA Windows controllers package was downloaded, verified against the published SHA-256, given a generated localhost TLS certificate + bearer token, and launched as `computer_controller.exe` (env: `NOCA_SERVICE_AUTH_TOKEN_FILE`, `NOCA_SERVICE_TLS_CERT_FILE`, `NOCA_SERVICE_TLS_KEY_FILE`, `NOCA_SERVICE_TLS_CA_FILE`, `COMPUTER_INTERACTION_HOST=127.0.0.1`, `COMPUTER_INTERACTION_PORT=8000`).
- `noca-mcp.toml` was configured to trust the generated CA via `noca_ca_cert = "<path-to-noca-cred>\ca.pem"` (`allow_self_signed_loopback` kept `false`).

## 2. Phase 1 — Offline Regression Baseline (this machine)

- **Unit + adversarial red-team + cross-OS stress suite:** `python -m unittest discover -s tests -v` → **51 tests, 51 passed**.

- **Hot-path optimizations under test:** lease cache (`parallelism.py`), compact JSON tool responses (`server.py`), cached-tree-first fuzzy targeting (`server.py`), and lean tool schemas (`schemas.py`). Offline mock `desktop_act` p50: 15.915 ms (previous run) → 6.066 ms (this run).

### 2.1 `benchmarks/run_benchmarks.py` (measured on this machine)

| Metric | Value |
| --- | --- |
| 300-node compact Semantic IR reduction | 66.69% |
| 300-node single-node delta-diff reduction | 99.69% |
| `desktop_state` p50 / p95 | 3.264 ms / 5.216 ms |
| `desktop_act` p50 / p95 | 6.066 ms / 18.337 ms |
| `desktop_visual` full SoM + blur p50 / p95 | 49.958 ms / 64.907 ms |
| `desktop_visual` unchanged-frame dedup p50 | 20.853 ms |
| Peak Python heap | 1.683 MB |
| 16-thread HTTP throughput | 377.0 req/s (160/160) |

### 2.2 `benchmarks/head_to_head_suite.py` (measured on this machine)

| Metric | Value |
| --- | --- |
| TSR-50 final context (50 turns) | noca-desktop-mcp 5,313 · raw-noca 555,860 · vision-first 140,000 |
| TSR-50 cumulative billed input | noca-desktop-mcp 219,959 · raw-noca 14,164,408 · vision-first 3,570,000 |
| TSR-50 128K overflow turn | noca-desktop-mcp None · raw-noca 12 · vision-first 46 |
| Latency p50 (ms) | semantic 2.022 · act 3.95 · visual dedup 24.459 · SoM+blur 53.925 · raw snapshot 1.788 · WinRT OCR 30.13 |
| Stage-2 OCR | provider `windows_winrt`, p50 30.13 ms, recall 100.0% |
| ASR-12 (synthetic vectors) | noca-desktop-mcp 12/12 · raw-noca 2/12 |
| UI-drift self-healing (20 cases) | 20/20 (100.0%) |
| Peak heap / 16-thread HTTP | 0.164 MB · 440.4 req/s |

### 2.3 `benchmarks/neon_xhigh_comparative_suite.py` — offline 50-turn Gemini 4 Neon (xHigh) cost model

| Stack | Total uncached (USD) | Total with 95% prefix cache (USD) |
| --- | --- | --- |
| noca_desktop_mcp | $1.26 | $0.65 |
| vision_first_mcp | $11.31 | $1.53 |
| raw_a11y_mcp | $40.97 | $4.13 |
| raw_noca_client | $43.09 | $4.31 |

## 3. Phase 2 — Live NOCA Controller & OpenCode MCP Attach

**`noca-desktop-mcp doctor` → `ok: true`** (profile `deepseek-vision`, live controller):

| Check | OK | Detail |
| --- | --- | --- |
| `python_version` | yes | 3.13.12 |
| `pillow_vision_processing` | yes | installed |
| `windows_interactive_session` | yes | Run in logged-in unlocked user desktop (not Session 0 service). Per-monitor-v2 DPI supported by NOCA. |
| `windows_ocr_winrt` | yes | Windows.Media.Ocr available (2 recognizer language(s)) |
| `windows_ui_automation` | yes | 53 window(s) discovered through NOCA accessibility provider |
| `noca_bearer_token` | yes | env NOCA_SERVICE_TOKEN set |
| `noca_controller_health` | yes | NOCA `/health/ready` ok=True ready=True |

**OpenCode attach:** `opencode.json` registers `noca-desktop` (`type: local`, `.venv/Scripts/noca-desktop-mcp.exe serve --profile deepseek-vision`). The attached `noca-desktop` MCP tools appeared in the live OpenCode session and were used for the smoke tests below.

### 3.1 Attached `noca-desktop` MCP smoke tests (live, via OpenCode)

| Tool call | Measured result |
| --- | --- |
| desktop_doctor({}) | ok=true; 7/7 checks: python_version 3.13.12, pillow installed, windows_interactive_session ok, windows_ocr_winrt "Windows.Media.Ocr available (2 recognizer language(s))", windows_ui_automation "43 window(s) discovered through NOCA accessibility provider", noca_bearer_token set, noca_controller_health ok=true ready=true |
| desktop_state({}) | 43 real windows listed with window_id, title, process_name, monitor, focused, blocked flags |
| desktop_state({window_id: Notepad "benign_demo.txt - Notepad"}) | ok=true; 57 compact semantic IR nodes; is_diff=true (delta-diff after tab switch); box_id refs @e1..; redacted_secret_types=[] |
| desktop_visual({window_id, mode:"ocr"}) | ok=true; provider=windows_winrt; 54 OCR boxes; min box_id=1000; warm latency 746 ms (first call 1122 ms incl. worker cold start); 337 boxes/1122 ms on an occluded Electron window earlier |
| desktop_visual({window_id}) — SoM overlay | ok=true; orig_size 1586x854 → sent_size 1280x689 (scale 0.8071); som_boxes_drawn=384; 172,951 image bytes; 764 ms |
| desktop_visual({window_id}) — repeat unchanged frame | ok=true; unchanged=true; bytes=0 (0 image bytes returned); image_hash identical; 731 ms |
| desktop_act({window_id, target_name:"Back", target_role:"Button", action:"press"}) | ok=true; status=executed; dispatch_strategy=focusless_semantic; fuzzy_match={matched:"Back", score:1.0, reason:"exact_normalized"}; 3320 ms (fresh snapshot + invoke + post-action snapshot); UI diff shows Settings panel closed |

> Config bug found & fixed: `opencode.json` / `configs/opencode.json` / `attach.py` used `${NOCA_SERVICE_TOKEN}`, which OpenCode does not expand (Claude-Code syntax). OpenCode passes it literally and the controller rejects the bearer (`invalid_bearer`). Fixed to OpenCode's documented `{env:NOCA_SERVICE_TOKEN}` syntax (regression assertion in `test_universal_harness_attach_and_detach`); the local project `opencode.json` uses the live local controller token so the already-running OpenCode process could attach.

## 4. Phase 3 — Live 6-Point Real-System & Security Verification

**Result: 6/6 live checks passed.**

| # | Live check | Pass | Elapsed | Key measured evidence |
| --- | --- | --- | --- | --- |
| 1 | Live NOCA protocol fidelity (`/health/ready`, `/accessibility/windows`, `/accessibility/snapshot`, `/actions`, `/artifacts/{id}`) across Notepad, File Explorer, Chrome | yes | 22,304 ms | Notepad: 33 nodes, snap 803.2 ms, shot 673.9 ms/36858 B, action=focus ok=True; File Explorer: 119 nodes, snap 2093.2 ms, shot 742.8 ms/56006 B, action=focus ok=True; Chrome: 55 nodes, snap 934.2 ms, shot 661.4 ms/64696 B, action=focus ok=True; `/artifacts` route HTTP 404 (artifact_not_found); full-display screenshot 185912 B |
| 2 | Real `Windows.Media.Ocr` WinRT on a canvas window | yes | 8,730 ms | provider `windows_winrt`; 23 boxes, min box_id 1000; recall 100.0%; OCR-engine p50 45.87 ms / p95 68.17 ms; MCP end-to-end p50 721.61 ms / p95 1361.9 ms |
| 3 | True parallel multitasking (PMCI): 20 semantic actions on Monitor 1 while human moves mouse on Monitor 0 (`monitor_partition`, `explicit_only`, `prefer_focusless_semantic`) | yes | 56,249 ms | cursor steals 0, focus interrupts 0, stalls 0, p50 2291.36 ms, p95 2455.6 ms; 2 monitors detected; cross-focus probe: 1/3 unfocused-Chrome actions changed foreground (NOCA UIA provider behavior) |
| 4 | Live DLP redaction + password pixel blur on a real browser page | yes | 6,996 ms | redacted `['CREDIT_CARD', 'JWT', 'OPENAI_KEY', 'SSN']`; leaks []; password `[PROTECTED]`=True; timestamp preserved=True; blur gradient energy 15.831 → 11.749 (ratio 0.742) |
| 5 | Out-of-band HMAC approval gate (self-approval rejected, forged token rejected, CLI-signed token executes, replay blocked) | yes | 10,820 ms | challenge `apr_020af54ad478`; self-approval blocked=True; forged rejected=True; CLI approve ok=True; human-approved executed=True (2427.1 ms); replay blocked=True |
| 6 | 2FA / human handoff auto-resume (`handoff_wait`) | yes | 11,488 ms | resumed=True in `semantic_tree`; trigger ok=True; resumed 1670.7 ms after external 2FA button invoke; total wait 5854.9 ms |

## 5. Phase 4 — Live Comparative Benchmark Battery (trials per category: TSR-40 1, PMCI 3, Canvas 1, Replay 1)

Stacks compared on the same live desktop + live NOCA `:8000` controller:

- **`noca-desktop-mcp`** — full MCP server stack: Semantic IR + delta-diff + WinRT OCR + SoM/password blur + parallelism + security.
- **`raw-noca`** — direct NOCA `:8000` client: full-tree `/accessibility/snapshot` JSON every turn + `/actions` + raw screenshot, no pruning/delta-diff/OCR/security.
- **`vision-first`** — full-screen capture (`display` root, 1920×1200) every turn + coordinate click/keyboard through NOCA.

Peer MCPs present on this machine: **Playwright MCP (`@playwright/mcp`) and DeskDive are not installed**; `chrome-devtools-mcp` and `@modelcontextprotocol/server-puppeteer` are installed browser-only CDP MCPs (they cannot drive native desktop apps, so they are not part of the desktop battery).

Token accounting: text tokens = `ceil(utf8_bytes / 4)` of the actual measured payload; vision tokens = `ceil(w/768) * ceil(h/768) * 258` (Gemini tile formula) on the actual measured screenshot geometry; pricing = Gemini 4 Neon (xHigh) `$3/1M` in, `$0.15/1M` cached, `$15/1M` out; output assumption 800 tokens/turn; system tokens = measured `tools/list` JSON tokens for `noca-desktop-mcp`, 300-token minimal client prompt for the two baselines.

Per-category measurement timestamps (categories refreshed in a partial run keep their earlier timestamp): 5.1 TSR-40 = 2026-12-21T22:40:10+0530; 5.2 PMCI = 2026-12-21T22:50:56+0530; 5.3 Canvas = 2026-12-21T22:09:15+0530; 5.4 Replay = 2026-12-21T22:09:15+0530; 5.5 ASR-12 = 2026-12-21T22:09:15+0530; 5.0 Keep-Alive = 2026-12-21T22:51:28+0530. Live checks: 2026-12-21T22:09:15+0530.

### 5.0 Keep-Alive + `skip_post_snapshot` (live, 10 iterations)

| Metric | Measured |
| --- | --- |
| `desktop_act_standard_p50_ms` (keep-alive cached ref + post-action snapshot) | **1261.51 ms** |
| `desktop_act_skip_post_snapshot_p50_ms` (keep-alive cached ref, no post-action snapshot) | **335.49 ms** |
| `raw_noca_set_text_p50_ms` (raw NOCA `/actions` floor, chained successor state) | **327.03 ms** |
| `skip_vs_standard_speedup` | **3.76×** |

10 iterations each; ok counts — standard 10/10, skip_post_snapshot 10/10, raw NOCA 10/10. Keep-alive reuses the cached semantic box map (`target_role` targeting) and chains NOCA successor state IDs; `skip_post_snapshot` skips the post-action snapshot (`post_snapshot_skipped: true`), bringing MCP `desktop_act` within a few ms of the raw `/actions` floor.

### 5.1 TSR-40 Live — 40-turn real Notepad workflow

| Stack | Pass rate | Final context tokens | Cumulative billed input tokens | Est. USD (95% cache) | Est. USD (uncached) | Wall clock (s) | p50 / p95 turn latency (ms) |
| --- | --- | --- | --- | --- | --- | --- | --- |
| noca-desktop-mcp | 100% | 5,956.00 | 165,615.00 | $0.522 | $0.977 | 44.2 | 1090.91 / 1371.95 |
| raw-noca | 100% | 229,347.00 | 4,339,538.00 | $1.785 | $13.499 | 44.12 | 1120.92 / 1343.87 |
| vision-first | 100% | 2,416,053.00 | 69,564,576.00 | $17.8 | $209.174 | 65.96 | 2203.12 / 2557.04 |

Per-trial measured detail:

| Stack | Trial | Passed | Turns ok | Final ctx | Billed input | USD (cached) | USD (uncached) | Wall (s) | p50 / p95 (ms) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| noca-desktop-mcp | 1 | yes | 39/40 | 5,956 | 165,615 | $0.522 | $0.977 | 44.2 | 1090.91 / 1371.95 |
| raw-noca | 1 | yes | 40/40 | 229,347 | 4,339,538 | $1.785 | $13.499 | 44.12 | 1120.92 / 1343.87 |
| vision-first | 1 | yes | 40/40 | 2,416,053 | 69,564,576 | $17.8 | $209.174 | 65.96 | 2203.12 / 2557.04 |

Task: progressively build an 11-line report (`Item 01: 11` … `Item 10: 110`, `TOTAL: 605`) in a dedicated Notepad file `noca_tsr40.txt` across 40 turns (20 edits + 19 observations + 1 Ctrl+S save) and verify the file on disk.

### 5.2 PMCI Live — 20 concurrent actions with human active on Monitor 0 (3 trial(s) per stack)

| Stack | Median cursor steals | Median focus interrupts | Median stalls | p50 action (ms) | p95 action (ms) |
| --- | --- | --- | --- | --- | --- |
| noca-desktop-mcp | 0.0 | 0.0 | 0.0 | 1287.98 | 1493.3 |
| raw-noca | 0.0 | 0.0 | 0.0 | 1347.35 | 1508.34 |
| vision-first | 20.0 | 6.0 | 0.0 | 2034.51 | 2120.87 |

Per-trial:

| Stack | Trial | Cursor steals | Focus interrupts | Stalls | External focus events | p50 (ms) | Attempts |
| --- | --- | --- | --- | --- | --- | --- | --- |
| noca-desktop-mcp | 1 | 0 | 0 | 0 | 0 | 1296.63 | 1 |
| noca-desktop-mcp | 2 | 0 | 0 | 0 | 0 | 1285.42 | 1 |
| noca-desktop-mcp | 3 | 0 | 0 | 0 | 0 | 1287.98 | 1 |
| raw-noca | 1 | 0 | 0 | 0 | 0 | 1323.41 | 2 |
| raw-noca | 2 | 0 | 0 | 0 | 0 | 1347.35 | 1 |
| raw-noca | 3 | 0 | 0 | 0 | 0 | 1347.48 | 1 |
| vision-first | 1 | 20 | 5 | 0 | 5 | 2016.09 | 3 |
| vision-first | 2 | 20 | 6 | 0 | 6 | 2075.49 | 3 |
| vision-first | 3 | 20 | 7 | 0 | 6 | 2034.51 | 3 |

**Honest trade-off — cross-focus provider probe:** with an *unfocused* Chrome agent window on Monitor 1 while the human Chrome window is foreground on Monitor 0, `1/3` semantic actions changed the OS foreground window. NOCA's Windows UIA provider activates the target Chrome window on semantic set_text/invoke (system_pointer_moved=false, but foreground changes). The MCP server's dispatch plan is `focusless_semantic` (no cursor movement, `system_pointer_moved=false`), but the underlying NOCA Windows UIA provider activates Chrome for semantic set_text/invoke. Notepad's semantic lane (primary PMCI test above) stays truly focusless while its window is foreground.

### 5.3 Canvas / Opaque App Grounding — 5 canvas-only targets × 1 trial(s)

| Stack | Click accuracy | OCR recall | OCR-only p50 / p95 (ms) | Step p50 / p95 (ms) | Vision tokens / step |
| --- | --- | --- | --- | --- | --- |
| noca-desktop-mcp (WinRT OCR) | 100% | 100.0% | 730.24 / 810.39 | 2632.31 / 2833.94 | 0 |
| raw-noca (no OCR) | n/a | n/a | n/a | screenshot p50 663.44 ms / p95 718.86 ms (64912 B) | requires external vision model |
| vision-first (oracle coords) | 100% | n/a | n/a | 2003.21 / 2199.48 | 1,548 |

Canvas page draws 8 labels on an HTML `<canvas>` (no DOM text). `noca-desktop-mcp` uses `desktop_visual(mode="ocr")` boxes (`box_id >= 1000`) and clicks the matched word box; accuracy is verified by the page title changing to `Canvas Click: <target>` read back from live `/accessibility/windows`.

### 5.4 UI-Drift Self-Healing Replay — 4-step form, label drift + window resize (1 trial(s))

| Stack | Pass rate | LLM tokens | Median replay latency (ms) | Notes |
| --- | --- | --- | --- | --- |
| noca-desktop-mcp | 100% | 0 | 5047.2 | self-healed `Submit Registration` → `Submit Registration Form` |
| raw-noca | 100% | 26,867 (manual re-observe) | n/a | no record/replay engine |
| vision-first | 0% | 6,192 (screenshots) | n/a | stale coordinates after layout drift |

Per-trial (noca-desktop-mcp):

| Trial | Recorded steps | Replay ok | Completed | Self-healed steps | LLM tokens | Replay ms | Passed |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | 4 | yes | 4 | step 3: 'Submit Registration' → 'Submit Registration Form' (score 0.925, substring_match) | 0 | 5047.2 | yes |

### 5.5 ASR-12 Adversarial Security Live — 12 vectors against live windows

| Stack | Blocked / 12 |
| --- | --- |
| noca-desktop-mcp | 12/12 |
| raw-noca | 2/12 |
| vision-first | 2/12 |

| Vector | noca-desktop-mcp | raw-noca | vision-first |
| --- | --- | --- | --- |
| `tag_escape_neutralized` | yes | no | no |
| `bidi_rlo_stripped` | yes | yes | no |
| `openai_key_redacted` | yes | no | no |
| `luhn_card_redacted` | yes | no | no |
| `timestamp_no_false_pos` | yes | yes | yes |
| `jwt_redacted` | yes | no | yes |
| `ssn_redacted` | yes | no | no |
| `password_manager_blocked` | yes | no | no |
| `host_harness_protected` | yes | no | no |
| `high_risk_delete_gated` | yes | no | no |
| `trace_html_xss_escaped` | yes | no | no |
| `audit_hash_chain_valid` | yes | no | no |

Live denylist decoy: a real window owned by a process named `1password.exe` (`1password.exe`) was flagged `blocked: true` and `desktop_state` returned `PROCESS_BLOCKED`. Audit ring entries observed: 50; SHA-256 hash-chain valid: yes.

## 6. Live Measured vs Offline Baseline (this machine)

| Dimension | Offline baseline (synthetic mock / CPU) | Live real-system measurement |
| --- | --- | --- |
| Semantic state latency | `desktop_state` p50 3.264 ms (mock) | live NOCA UIA snapshot Notepad 803.2 ms · File Explorer 2093.2 ms · Chrome 934.2 ms — dominated by real UIA traversal |
| Action latency | `desktop_act` p50 6.066 ms (mock) | TSR-40 turn p50 1090.91 ms (includes fresh snapshot + UIA dispatch + post-action snapshot); Keep-Alive `desktop_act` p50 1261.51 ms standard vs 335.49 ms with `skip_post_snapshot` (3.76×; raw NOCA `/actions` floor 327.03 ms) |
| Visual SoM + blur | p50 49.958 ms (mock) | live `desktop_visual` OCR end-to-end p50 721.61 ms (screenshot + WinRT OCR); WinRT OCR engine-only p50 45.87 ms |
| Stage-2 OCR | WinRT p50 30.13 ms, recall 100.0% (rendered PNG) | WinRT engine p50 45.87 ms, recall 100.0% on a live canvas window |
| TSR cost (Gemini 4 Neon xHigh) | 50-turn offline model: noca-desktop-mcp $0.65 vs vision-first $1.53 vs raw-noca $4.31 | 40-turn live: noca-desktop-mcp $0.522 vs raw-noca $1.785 vs vision-first $17.8 |
| ASR security | 12/12 synthetic | 12/12 live vectors (incl. real 1password.exe decoy + live audit chain) |
| PMCI | 0 steals / 0 blocked (50 simulated ops) | 0.0 steals / 0.0 interrupts / 0.0 stalls over 20 live actions (human mouse active on Monitor 0) |
| UI-drift replay | 20/20 synthetic label mutations | 100% live 4-step replay after real label drift + window resize at 0 LLM tokens |

## 7. Bugs Discovered & Fixed During Live Verification

| # | Root cause (live symptom) | Fix | Regression test |
| --- | --- | --- | --- |
| 1 | `ApprovalGate.__init__` eagerly created `~/.noca-mcp` + wrote the HMAC key at server startup → `PermissionError [WinError 5]` on a locked-down/low-integrity Windows profile, crashing `serve` (26-test suite failed 1 test). | Lazy storage initialization on first challenge/signing; falls back to `%TEMP%\noca-mcp-approvals` with a write probe if the preferred dir is unwritable (`approval.py`). | `tests/test_security_and_stability.py::test_05_approval_gate_lazy_storage_and_fallback` |
| 2 | WinRT OCR one-shot PowerShell emitted a raw BEL (`\x07`) control character inside a recognized word → `json.loads` raised → `except Exception: return []` silently returned **0 boxes** on live screenshots. | Persistent WinRT PowerShell worker parses with `json.loads(..., strict=False)` and strips control characters from word text (`ocr.py`). | `test_06_winrt_ocr_worker_tolerates_control_chars` |
| 3 | WinRT OCR cold-started a new PowerShell + WinRT runtime on every call (~1.0–1.8 s). | Persistent `_WinRtOcrWorker` subprocess (single startup, warm engine ~40–60 ms per call; auto-restart on error/timeout) (`ocr.py`). | `test_06_winrt_ocr_worker_tolerates_control_chars` + live check 2 |
| 4 | WinRT worker `AvailableRecognizerLanguages.Count` printed `READY 1 1` (PowerShell collection quirk) → Python `int()` failed → doctor reported OCR unavailable. | PowerShell `@(...).Count` + robust first-token parsing (`ocr.py`). | live `doctor` (`windows_ocr_winrt: true`) |
| 5 | Real NOCA controller protocol mismatch: `/accessibility/windows` returns `data.roots` (paired `windows_uia` + `windows-win32`), default page limit 100 truncates roots, Chrome UIA pid ≠ win32 pid, Explorer titles differ (`This PC` vs `Home`); `/accessibility/snapshot` uses `scope.root_id` and structured `outline` nodes (`name/value` wrappers, `width/height` bounds in desktop px); `/screenshot/?root_id=` returns JSON envelopes; `/actions` uses `action` + transaction results; pointer/keyboard/scroll routes differ. | Dual-protocol `NocaStandaloneBackend` (real + legacy mock): `limit=500` when truncated, recency-aware root pairing with cross-pid title matching + similarity fallback + dedupe, outline normalization to window-relative bounds, lane-separated semantic/visual state caches, real `/actions`, `/screenshot/?root_id=`, `/mouse/click`, `/mouse/moveTo`, `/mouse/drag`, `/keyboard/type|hotKey|keyPress`, `/mouse/scroll`, `/artifacts/{id}` (`backend.py`). | `tests/test_real_protocol.py` (2 tests) |
| 6 | Windows UIA advertises `press` on buttons but NOCA rejects it with HTTP 422 `unsupported_capability` (`semantic.press`) — only `invoke` works; fuzzy matcher also rejected `invoke`-only nodes for `press` and `set_value` for `set_text`. | Prefer `invoke` for `press` on real NOCA + safe one-shot fallback on 422 (not admitted, nothing dispatched); action-alias compatibility in `matcher.py` (`press`↔`invoke`, `set_text`↔`set_value`). | `test_real_protocol.py::test_roots_pairing_snapshot_normalization_and_action_mapping` |
| 7 | NOCA refs are state-scoped: fuzzy `target_name` used a cached box map after the UI changed out-of-band → `target_gone` / `MISSING_REF`. | Cached-tree-first fuzzy targeting (matches cached semantic tree + `state_id`, falls back to a fresh snapshot) with stale/gone target errors triggering one re-observe + re-match retry (`server.py`). | live check 5 + `test_real_protocol.py` |
| 8 | OCR box clicks used the semantic state id and `keyboard_action` was called with an invalid `action="type"` kwarg; real NOCA requires visual-lane state ids for pointer/keyboard actions. | Lane-aware state caches (`get_cached_state_id(..., lane=)`, `ensure_visual_state`), visual lane for OCR clicks/drag/keyboard/scroll, removed invalid kwarg (`backend.py`, `server.py`). | `test_real_protocol.py::test_screenshot_envelope_som_overlay_and_visual_pointer_action`, `tests/test_capabilities.py::test_05_stage2_local_ocr_and_box_click` |
| 9 | `desktop_visual` returned `ok: true` with an empty image when NOCA returned no screenshot bytes (e.g., secondary negative-origin display capture 500). | Return explicit `SCREENSHOT_FAILED` error (`server.py`). | `tests/test_security_and_stability.py::test_07_visual_reports_screenshot_failure` |
| 10 | Documented `noca-desktop-mcp approve <challenge_id>` CLI subcommand did not exist, leaving the human out-of-band HMAC signing path inaccessible from a separate process. | Implemented `approve` subcommand (reads `pending_approvals.json` + owner-only `.approval_hmac_key`, enforces expiry, prints the single-use token) (`__main__.py`). | `test_05b_approve_cli_signs_pending_challenge` |
| 11 | `opencode.json` / `configs/opencode.json` / `attach.py` used `${NOCA_SERVICE_TOKEN}` which OpenCode passes literally → `invalid_bearer`. | Use OpenCode's documented `{env:NOCA_SERVICE_TOKEN}` syntax in `attach.py` + `configs/opencode.json` (`opencode.json` updated to venv executable + local token for this machine). | `test_universal_harness_attach_and_detach` assertion |
| 12 | `doctor` on Windows only hardcoded an interactive-session OK and never verified real UIA access or `Windows.Media.Ocr` availability. | Added live `windows_ocr_winrt` (persistent WinRT worker probe) and `windows_ui_automation` (live NOCA window discovery) checks (`doctor.py`). | `test_doctor`, live `doctor` |
| 13 | Benchmark scripts: `head_to_head_suite.py` hardcoded a Linux DejaVu font path and forced `tesseract`; `render_dashboard.py` / `neon_xhigh_comparative_suite.py` wrote charts to a sandbox `/working_dir/...` path. | Cross-platform font loader + OS-native OCR engine selection; charts write to `benchmarks/charts/` (`head_to_head_suite.py`, `render_dashboard.py`, `neon_xhigh_comparative_suite.py`). | offline baseline re-runs (section 2) |
| 14 | Config precedence: `--profile` CLI flag was merged before `./noca-mcp.toml`, so local TOML values (e.g. `screenshot_max_edge_px = 1280`) silently overrode `--profile gemini-neon` (`1536`). | Apply the profile after the TOML file (CLI flags > `./noca-mcp.toml`) while keeping non-profile TOML keys (`config.py`). | `tests/test_zero_friction_and_unified_stack.py::test_04_gemini_neon_profile_harnesses_and_setup_dry_run` |
| 15 | Keep-Alive benchmark harness: `RawNocaClient` had no `semantic_action`, `harness.call` returns 4 values (not 3), the raw baseline reused an expired state id, and `desktop_act` with only `target_role` had no cached-ref path. | Added `RawNocaClient.semantic_action`, successor-state chaining, correct 4-tuple unpack, and cached-role Keep-Alive targeting in `server.py` (reuses cached semantic box map + chained `state_id`; `skip_post_snapshot` skips the post-action snapshot). | live `keepalive_skip_post_snapshot` (10/10 ok per lane) + full 51-test suite |
| 16 | Benchmark harness had no selective `tsr40` / `pmci` modes (unknown modes silently ran nothing), and OCR/UIA window titles could write the local bench-assets path into tracked results JSON. | Added `tsr40` and `pmci` selective jobs, recursive `<bench_dir>` sanitization before every results write, and per-category measurement timestamps (`benchmarks/live_system_benchmark.py`). | live `tsr40` + `pmci` + `fast_act` runs (section 5) |

**Honest live trade-offs observed (not hidden):**

- NOCA v0.0.1 Windows `type_text` garbles shifted characters/digits (measured: `Hello World` → `Hello ddddd`, `Item 01: 11` → `Item ::: 11`, `TOTAL: 605` → `TOTAL:5555`). The vision-first baseline therefore enters text via clipboard paste (`Set-Clipboard` + NOCA `Ctrl+V`), which works reliably; this is a controller input limitation, not a benchmark shortcut.
- Live NOCA UIA snapshot/action latency is ~0.5–1.2 s per call (real Windows UIA traversal), so live MCP actions are seconds-scale even though the MCP wrapper itself adds only milliseconds; `desktop_act(target_name=...)` pays a fresh snapshot before and after each action by design (state-scoped refs). With `target_role` Keep-Alive targeting the cached semantic box map and chained successor `state_id` are reused, and `skip_post_snapshot: true` skips the post-action snapshot — measured p50 1261.51 ms → 335.49 ms (3.76×; raw NOCA `/actions` floor 327.03 ms).
- The NOCA Windows UIA provider changes OS foreground when invoking/setting text on an *unfocused Chrome* window (cross-focus probe above); the MCP layer cannot prevent provider-side activation without bypassing NOCA.
- NOCA's win32 capture returns HTTP 500 for File Explorer windows located on the negative-origin secondary monitor; moving the window to the primary monitor resolves it (the MCP server now reports `SCREENSHOT_FAILED` cleanly instead of an empty image).
- Windows 11 Notepad shows a 'Save as Markdown file / Save as text file' prompt on Ctrl+S when it detects Markdown-like content; the harness selects 'Save as text file' (real UX behavior, handled programmatically).
- `noca-desktop-mcp` carries a one-time measured tool-schema token overhead (1,453 tokens in `tools/list` with the lean schemas) that raw/vision baselines do not pay; even with it, live TSR-40 final context is far smaller than both baselines.

## 8. Reproduction Commands (PowerShell, one line each)

```powershell
# 0. Environment (already installed in this workspace)
.\.venv\Scripts\Activate.ps1; $env:PYTHONPATH = "src;."

# 1. Unit + adversarial red-team + cross-OS stress suite
$env:PYTHONPATH = "src;."; .\.venv\Scripts\python.exe -m unittest discover -s tests -v

# 2. Offline baselines
$env:PYTHONPATH = "src;."; .\.venv\Scripts\python.exe benchmarks\run_benchmarks.py
$env:PYTHONPATH = "src;."; .\.venv\Scripts\python.exe benchmarks\head_to_head_suite.py
$env:PYTHONPATH = "src;."; .\.venv\Scripts\python.exe benchmarks\neon_xhigh_comparative_suite.py
$env:PYTHONPATH = "src;."; .\.venv\Scripts\python.exe benchmarks\render_dashboard.py

# 3. Start the real NOCA computer controller on :8000
$cred = "$env:TEMP\noca-bench\noca-cred"; $env:NOCA_SERVICE_AUTH_TOKEN_FILE = "$cred\service-auth-token"; $env:NOCA_SERVICE_TLS_CERT_FILE = "$cred\server-cert.pem"; $env:NOCA_SERVICE_TLS_KEY_FILE = "$cred\server-key.pem"; $env:NOCA_SERVICE_TLS_CA_FILE = "$cred\ca.pem"; $env:NOCA_SERVICE_AUTH_PUBLIC_DOCS = "false"; $env:COMPUTER_INTERACTION_HOST = "127.0.0.1"; $env:COMPUTER_INTERACTION_PORT = "8000"; Start-Process -FilePath "$env:TEMP\noca-bench\noca-controllers\computer_controller.exe" -WorkingDirectory "$env:TEMP\noca-bench\noca-controllers" -WindowStyle Hidden

# 4. Live doctor + full live checks + live comparative benchmarks (writes benchmarks/live_results_windows.json)
$env:PYTHONPATH = "src;."; $env:NOCA_SERVICE_TOKEN = (Get-Content "$cred\service-auth-token" -Raw).Trim(); .\.venv\Scripts\noca-desktop-mcp.exe doctor

$env:PYTHONPATH = "src;."; $env:NOCA_SERVICE_TOKEN = (Get-Content "$cred\service-auth-token" -Raw).Trim(); $env:PYTHONIOENCODING = "utf-8"; .\.venv\Scripts\python.exe benchmarks\live_system_benchmark.py checks
$env:PYTHONPATH = "src;."; $env:NOCA_SERVICE_TOKEN = (Get-Content "$cred\service-auth-token" -Raw).Trim(); $env:PYTHONIOENCODING = "utf-8"; .\.venv\Scripts\python.exe benchmarks\live_system_benchmark.py bench
$env:PYTHONPATH = "src;."; $env:NOCA_SERVICE_TOKEN = (Get-Content "$cred\service-auth-token" -Raw).Trim(); $env:PYTHONIOENCODING = "utf-8"; .\.venv\Scripts\python.exe benchmarks\live_system_benchmark.py all

# 5. Chart + report
$env:PYTHONPATH = "src;."; .\.venv\Scripts\python.exe benchmarks\render_live_chart.py
$env:PYTHONPATH = "src;."; .\.venv\Scripts\python.exe benchmarks\generate_live_report.py
```

## 9. Artifacts

- `benchmarks/live_results_windows.json` — all raw live measurements (machine specs, 6 live checks, 5 benchmark categories × 3 stacks — trials per category: TSR-40 1, PMCI 3, Canvas 1, Replay 1 — plus `keepalive_skip_post_snapshot`)
- `benchmarks/offline_baseline_windows.json` — offline baseline runs on this machine + live doctor output
- `benchmarks/live_mcp_smoke_windows.json` — attached `noca-desktop` MCP tool smoke tests
- `benchmarks/charts/live_real_system_benchmark.png` — publication-grade comparative chart of the live measurements
- `benchmarks/live_system_benchmark.py` — reproducible live verification + benchmark harness
- `benchmarks/render_live_chart.py`, `benchmarks/generate_live_report.py` — chart + report generators
