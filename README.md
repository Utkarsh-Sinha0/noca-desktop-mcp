<p align="center">
  <img src="assets/hero-banner.svg" alt="noca-desktop-mcp — Built for NVIDIA Open Computer Agent (NOCA)" width="100%"/>
</p>

<p align="center">
  <strong>Version 1.0.0</strong> · <a href="https://pypi.org/project/noca-desktop-mcp/"><strong>PyPI</strong></a> · <a href="https://registry.modelcontextprotocol.io"><strong>Official MCP Registry</strong></a> · <strong>Source-Available (Free ≤$10M · Commercial &gt;$10M)</strong> · <strong>Built for NVIDIA NOCA</strong> · <strong>Python 3.11+ (0 Core Deps)</strong> · <strong>Windows · macOS · Linux</strong> · <strong>51 / 51 Tests Passing</strong>
</p>

<!-- mcp-name: io.github.Utkarsh-Sinha0/noca-desktop-mcp -->

## What Is `noca-desktop-mcp`? (In 30 Seconds)

If you have ever tried letting an AI agent control your computer, you have probably hit at least one of these four walls:

1. **It hijacks your mouse and keyboard** so you cannot keep working while the agent runs.
2. **It burns through API credits** by sending full-screen screenshots or massive raw UI trees on every single click.
3. **It is a security liability**—reading your passwords, API keys, or credit cards straight into the model prompt with no approval gate or audit trail.
4. **It locks you into one OS, one cloud vendor, or one model** (closed macOS-only apps, cloud video streaming, or heavy Docker containers).

**`noca-desktop-mcp` solves all four in one lightweight, source-available Python package—built on top of [NVIDIA Open Computer Agent (NOCA)](https://github.com/NVIDIA/NOCA).**

It turns NVIDIA NOCA into a clean, plug-and-play **Model Context Protocol (MCP)** server that gives **any AI model** (local Ollama/vLLM, DeepSeek, Gemini, Claude, GPT) and **any AI harness** (OpenCode, Claude Code, Claude Desktop, Cursor, Windsurf, Zed, Cline, Roo, Codex) safe, unified control over:

- **Desktop (`:8000`)** — Click, type, inspect, and automate native apps via OS accessibility APIs without stealing your mouse.
- **Browser (`:8001`, optional)** — Direct Chrome DevTools Protocol (CDP) control for DOM, Shadow DOM, and console with zero window focus theft.
- **Terminal (`:8002`, optional)** — Persistent Bash/PowerShell execution and file I/O under the exact same security boundary.

> **New to MCP or desktop automation?** You do not need Docker, manual JSON editing, or a cloud subscription. Run `pip install`, `setup`, and `studio`—you get a visual toggle dashboard to turn Desktop, Browser, and CLI on or off with plain-English explanations of what each switch changes. See the step-by-step [Getting Started Guide](docs/GETTING_STARTED.md).

## Why NVIDIA NOCA? (The Architectural Advantage)

Most computer-use agents treat your desktop like a mute video feed: take a full-resolution screenshot, ask a vision model to guess `(x, y)` pixels, move the physical mouse, click, and repeat. That approach is slow, expensive, fragile when windows resize, and impossible to run alongside a human user.

**[NVIDIA Open Computer Agent (NOCA)](https://github.com/NVIDIA/NOCA)** takes a fundamentally superior systems architecture—and `noca-desktop-mcp` unlocks it for the entire MCP ecosystem:

- **Native Semantic Execution over Blind Pixels:** NOCA exposes structured OS accessibility trees and semantic actions (`:8000`) directly over authenticated local HTTPS. Actions target real UI controls rather than brittle pixel coordinates—so your physical mouse stays untouched.
- **Clean Multi-Controller Separation:** Instead of forcing everything through screen captures, NVIDIA NOCA separates **Desktop (`:8000`)**, **Browser CDP (`:8001`)**, and **Terminal (`:8002`)** into purpose-built local controllers.
- **Enterprise-Ready Sandboxing Optionality:** NOCA natively supports both bare-metal local execution and isolated VMs (OpenShell + Multipass/SSH) under an **Apache-2.0** license.
- **What `noca-desktop-mcp` Adds on Top of NOCA:** Raw NOCA returns full accessibility trees and has no MCP layer, local OCR, DLP redaction, human approval gate, or workflow replay. `noca-desktop-mcp` cuts TSR-40 context size by **97.4%** (`229,347 → 5,956` tokens), adds Keep-Alive `skip_post_snapshot` (**335.5 ms** p50, within ~8 ms of raw NOCA `/actions`), adds 0-vision-token WinRT OCR and 0-LLM-token self-healing replay, and brings live security from **2/12 → 12/12** blocked—while auto-mitigating upstream NOCA `v0.0.1` quirks.

## How `noca-desktop-mcp` Compares (Major & Minor Competitors)

Architectural comparison across major computer-use platforms and peer MCP servers (verified capabilities—no fabricated competitor scores).  
*Legend: 🟢 Full / Best-in-class · 🟡 Partial / Limited · 🔴 Missing / Restricted*

| Platform / Project | Category | OS Support | Bring Any Model & MCP Client | Desktop + Browser CDP + CLI | Mouse Isolation (Semantic) | Local OCR & Self-Healing Replay | Pre-LLM DLP, Blur, HMAC Approvals & Audit | Zero-Docker Core |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| **`noca-desktop-mcp` + NVIDIA NOCA** | **MCP + NOCA** | 🟢 **Windows, macOS, Linux** | 🟢 **Any model, any MCP client** | 🟢 **All 3 unified & toggleable** | 🟢 **Yes (0 steals measured)** | 🟢 **Yes (0 vision / 0 LLM tok)** | 🟢 **Yes (12/12 ASR-12)** | 🟢 **Yes (0 core deps)** |
| **OpenAI Skydive** | Major (Closed) | 🔴 macOS-only at launch (EEA/UK/CH Pro restricted) | 🔴 No (ChatGPT Pro/Business only) | 🟡 Cloud video stream | 🟡 Shared/session-bound | 🟡 Cloud video model | 🟡 Vendor cloud-managed | 🟡 Proprietary desktop app |
| **Anthropic Computer Use** | Major (API) | 🟡 Via VM / container harness | 🔴 No (Claude API only) | 🟡 Screenshot + bash harness | 🔴 No (coordinate clicks) | 🔴 No (screenshot loop) | 🔴 User must build | 🔴 Usually Docker/VM |
| **trycua/cua (Cua)** | Major (OSS) | 🟢 macOS / Linux / Windows VMs | 🟢 Multi-model SDK / MCP | 🟡 VM-based desktop + shell | 🟢 VM-isolated | 🟡 Vision-heavy | 🟡 Sandbox-level (no pre-LLM DLP/HMAC) | 🔴 No (VM/container required) |
| **browser-use** | Major (OSS) | 🟢 Cross-OS | 🟢 Multi-model | 🔴 Browser only (no native desktop/CLI) | 🟡 Browser-only | 🟡 DOM-based | 🔴 No desktop DLP / HMAC gate | 🟡 Playwright/browser deps |
| **Raw NVIDIA NOCA** | Foundation (OSS) | 🟢 Windows, macOS, Linux | 🟡 Custom HTTP client (no built-in MCP) | 🟡 Separate `:8000` / `:8001` / `:8002` | 🟢 Yes (semantic `:8000`) | 🔴 No (manual re-observe) | 🔴 No (2/12 ASR-12) | 🟡 Optional VM |
| **Windows-MCP** (`cursortouch`) | Peer MCP | 🔴 Windows only | 🟢 Yes (MCP) | 🔴 Desktop only (no CDP/CLI bridge) | 🟡 Mixed UIA / pointer | 🔴 No self-healing replay | 🔴 No DLP / HMAC / SHA-256 audit | 🟡 Python + deps (`uvx`) |
| **computer-use-mcp / go_computer_use** | Peer MCP | 🟢 Cross-OS / Go | 🟢 Yes (MCP) | 🟡 Screenshot / pointer desktop | 🔴 No (shared hardware cursor) | 🔴 No | 🔴 No DLP / blur / HMAC / audit | 🟢 Native binary / Node |
| **UI-TARS MCP** | Peer MCP | 🟢 Cross-OS | 🟡 Vision-model centric | 🟡 Screenshot / coordinate desktop | 🔴 No (shared hardware cursor) | 🔴 Vision model every turn | 🔴 No DLP / blur / HMAC / audit | 🔴 Heavy vision stack |

## Live Real-System Benchmarks (Windows 11 + NVIDIA NOCA `:8000`)

Every number below was measured live on **Windows 11 (Ryzen 7 5800H, RTX 3060, dual-monitor Per-Monitor-v2 DPI)** against official NVIDIA NOCA `v0.0.1` (`computer_controller.exe` on `https://127.0.0.1:8000`). Full raw JSON, methodology, and reproduction commands live in [`LIVE_BENCHMARK_REPORT.md`](LIVE_BENCHMARK_REPORT.md).

| Benchmark Category | `noca-desktop-mcp` `1.0.0` | Raw NOCA Client | Vision-First Baseline |
| --- | --- | --- | --- |
| **TSR-40** (40-turn real Notepad workflow) | 🟢 **100%** pass · **5,956** final ctx tok | 🟡 100% pass · 229,347 final ctx tok | 🔴 100% pass · 2,416,053 final ctx tok |
| Cumulative billed input tokens (TSR-40) | 🟢 **165,615** | 🟡 4,339,538 | 🔴 69,564,576 |
| Est. API cost (Gemini 4 Neon xHigh: 95% cache / uncached) | 🟢 **$0.522 / $0.977** | 🟡 $1.785 / $13.499 | 🔴 $17.800 / $209.174 |
| TSR-40 wall time / turn latency p50 | 🟢 **44.2 s** / **1,090.91 ms** | 🟢 44.12 s / 1,120.92 ms | 🔴 65.96 s / 2,203.12 ms |
| **PMCI** cursor steals / interrupts / stalls (3-trial median) | 🟢 **0 / 0 / 0** (p50 1,287.98 ms) | 🟢 0 / 0 / 0 (p50 1,347.35 ms) | 🔴 20 / 6 / 0 (p50 2,034.51 ms) |
| **Canvas OCR** click accuracy / vision tokens | 🟢 **100% / 0 tok** (WinRT OCR p50 730.24 ms) | 🔴 n/a (no OCR) | 🟡 100% (oracle) / 1,548 tok/step |
| **UI-Drift Replay** pass rate / LLM tokens | 🟢 **100% / 0 tok** (self-healed 1×, 5,047.2 ms) | 🟡 100% / 26,867 tok | 🔴 0% / 6,192 tok |
| **ASR-12 Live Security** attacks blocked | 🟢 **12 / 12** (real `1password.exe` blocked) | 🔴 2 / 12 | 🔴 2 / 12 |
| **MCP `tools/list` schema overhead** | 🟢 **1,453 tokens** (9 tools) | — | — |

### Keep-Alive + `skip_post_snapshot` Microbenchmark (Live, 10 Iterations)

| Execution Lane | Measured p50 Latency | Pass Rate |
| --- | --- | --- |
| `desktop_act` standard (cached ref + post-action snapshot) | 🟡 **1,261.51 ms** | 🟢 10 / 10 |
| `desktop_act` with `skip_post_snapshot: true` | 🟢 **335.49 ms** (**3.76×** faster) | 🟢 10 / 10 |
| Raw NOCA `/actions` `set_text` floor | 🟢 **327.03 ms** | 🟢 10 / 10 |

On offline mock benchmarks (`benchmarks/run_benchmarks.py`), wrapper overhead is **6.066 ms** p50 for `desktop_act`, **3.264 ms** p50 for `desktop_state`, **1.683 MB** peak heap, and **377.0 req/s** across 16 concurrent threads (**51 / 51** unit and integration tests passing).

![Live Real-System Comparative Benchmark](benchmarks/charts/live_real_system_benchmark.svg)

## Architecture at a Glance

```mermaid
flowchart LR
    classDef nvDark fill:#111411,stroke:#76B900,color:#FFFFFF,stroke-width:2px;
    classDef nvLight fill:#F2F8E6,stroke:#76B900,color:#111411,stroke-width:1.5px;
    classDef nvNode fill:#FFFFFF,stroke:#374151,color:#111411,stroke-width:1.2px;

    A["Any AI Client &amp; Model<br/>(Claude Code, OpenCode, Cursor,<br/>Windsurf, Zed, Cline, Ollama)"]:::nvNode -->|MCP stdio · 1,453-tok schema| B["noca-desktop-mcp 1.0.0<br/>Pure Python 3.11+ Core"]:::nvDark
    subgraph S["Security &amp; Parallelism Boundary"]
        B --> C["DLP Redactor &amp; Password Blur<br/>Prompt-Injection Fence · Denylist"]:::nvLight
        C --> D["Out-of-Band HMAC Approvals<br/>Commit WAL · SHA-256 Audit Log"]:::nvLight
        D --> E["3-Stage Perception &amp; Execution<br/>1: Semantic UIA · 2: WinRT OCR · 3: SoM Vision"]:::nvLight
    end
    E -->|":8000 (Toggleable)"| F["NVIDIA NOCA Desktop<br/>Focusless UIA + Keep-Alive"]:::nvDark
    E -->|":8001 (Optional)"| G["NVIDIA NOCA Browser CDP<br/>DOM / Shadow DOM / Console"]:::nvNode
    E -->|":8002 (Optional)"| H["NVIDIA NOCA Terminal<br/>Persistent Shell + FS I/O"]:::nvNode
```

Read the full technical deep-dive in [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md).

## Plug-and-Play Quickstart (3 Commands)

### Prerequisites
- **Python 3.11+** (Windows, macOS, or Linux)
- **NVIDIA NOCA** running locally on `https://127.0.0.1:8000` (see [NVIDIA/NOCA](https://github.com/NVIDIA/NOCA)). Browser (`:8001`) and Terminal (`:8002`) are optional and degrade cleanly if not running.

### Install, Configure & Verify

```bash
# 1. Install from PyPI (includes Pillow for SoM overlays & password blur)
pip install "noca-desktop-mcp[vision]"

# 2. Auto-discover NOCA credentials, write config, and attach to installed AI harnesses
noca-desktop-mcp setup --profile deepseek-vision --harness auto
noca-desktop-mcp doctor
```

*(For local development or zero-dependency semantic-only mode: `git clone https://github.com/Utkarsh-Sinha0/noca-desktop-mcp && cd noca-desktop-mcp && pip install -e .`)*

1. **`setup`** discovers your local NOCA credentials and CA certificate, generates `noca-mcp.toml`, and attaches to installed AI harnesses automatically.
2. **`doctor`** verifies Python, NOCA health, TLS, OCR backend, and security gates in one pass.
3. **`studio`** (optional) launches a local-only web customizer at `127.0.0.1` so you can toggle Desktop, Browser, and CLI on or off visually with live impact notices.

```bash
noca-desktop-mcp studio
```

### Attach to Any Harness

```bash
# Auto-detect installed clients (OpenCode, Claude Code, Claude Desktop, Cursor, Windsurf, Zed, Cline, Roo)
noca-desktop-mcp attach --auto

# Or target a specific harness and model profile
noca-desktop-mcp attach --harness claude-code --profile claude-frontier
noca-desktop-mcp attach --harness opencode --profile gemini-neon
noca-desktop-mcp attach --harness cursor --profile deepseek-vision
```

<details>
<summary><strong>Manual JSON config (works in any stdio MCP client, Codex, or NVIDIA NOCA CLI)</strong></summary>

```json
{
  "mcpServers": {
    "noca-desktop": {
      "command": "noca-desktop-mcp",
      "args": ["serve", "--config", "/path/to/noca-mcp.toml"],
      "env": {
        "NOCA_SERVICE_TOKEN": "${NOCA_SERVICE_TOKEN}"
      }
    }
  }
}
```

See [`docs/HARNESS_GUIDE.md`](docs/HARNESS_GUIDE.md) for client-specific instructions (OpenCode, Claude Code, Claude Desktop, Cursor, Windsurf, Zed, Cline, Roo, Codex, `noca mcp add`, and local Ollama/vLLM).

</details>

## Visual Customizer & Modular Capabilities

Run `noca-desktop-mcp studio` (or edit `[capabilities]` in `noca-mcp.toml`) to independently toggle:

| Module | Endpoint | MCP Tools Exposed | When Disabled |
| --- | --- | --- | --- |
| **Desktop Control** | `:8000` | `desktop_state`, `desktop_act`, `desktop_visual`, `desktop_input`, `desktop_workflow`, `desktop_control`, `desktop_doctor` | Removed from `tools/list`, blocked with `CAPABILITY_DISABLED` |
| **Browser Control** | `:8001` (CDP) | `browser_bridge` | Removed from `tools/list`, blocked with `CAPABILITY_DISABLED` |
| **CLI / Terminal** | `:8002` | `terminal_exec` | Removed from `tools/list`, blocked with `CAPABILITY_DISABLED` |

Every toggle previews its exact impact on exposed tools, token overhead, and permissions before saving, and hot-reloads live into any running `noca-desktop-mcp serve` instance.

### Choosing a Built-In Profile

| Profile | Best For | How It Behaves |
| --- | --- | --- |
| `deepseek-text` | Text-only models, local Ollama/vLLM, lowest cost | Semantic UIA + local WinRT OCR; vision disabled (**0 image bytes**). |
| `deepseek-vision` | Everyday coding & desktop tasks (recommended default) | Semantic-first + 1280px window-cropped SoM screenshots + quadrant zoom + dedup. |
| `gemini-neon` | Gemini vision models | Tuned to 768×768 vision tile grid (`1536px` max edge) + fast micro-macro batching. |
| `claude-frontier` | Claude Code / Claude Desktop | Full semantic + 1600px SoM vision + lean schema budget. |
| `voice-fast` | Voice-driven agents & rapid macros | Compact trees + short settle timers + micro-macro batching. |
| `ultra-lite` | Low-RAM laptops & VMs | Minimum memory and token footprint. |
| `enterprise-locked` | Regulated / high-security machines | Read-only `observe` preset, strict DLP, mandatory out-of-band HMAC approvals, 500-entry audit ring. |

## Security & Trust Model

Every tool call passes through a single deterministic safety pipeline before data leaves your machine or touches an app:

- **Pre-LLM DLP Redaction:** Automatically redacts Luhn-verified credit cards, API keys, JWTs, SSH private keys, and SSNs from accessibility trees, OCR text, and terminal output.
- **Password-Field Pixel Blur:** Applies Gaussian blur over protected/password fields before any screenshot is encoded.
- **Prompt-Injection Fencing & Denylist:** Strips BiDi overrides and delimiter escapes from untrusted UI text; blocks inspection or interaction with password managers (e.g., `1password.exe`, KeePass, Bitwarden) and your host coding harness by default.
- **Out-of-Band Human Approval:** High-risk actions (send, delete, payment, shell escalation) pause and require confirmation outside the model context via `noca-desktop-mcp approve <challenge_id>`.
- **Commit WAL & Tamper-Evident Audit Chain:** Durable `PENDING`/`COMMITTED` write-ahead log for side-effecting steps plus a SHA-256 hash-chained audit ring and XSS-safe HTML trace viewer.

See [`SECURITY.md`](SECURITY.md) for the full threat model and vulnerability reporting policy.

## What to Expect: Mouse Behavior, Limitations & Known Caveats

Engineering honesty matters more than demo polish. Here is what to expect on a real machine:

- **Mouse & focus behavior in normal use:**
  - **Zero cursor theft** for semantic `desktop_act`, `browser_bridge` (`:8001`), and `terminal_exec` (`:8002`). Your mouse stays free on your screen.
  - **Shared cursor for coordinate fallbacks:** If a model invokes `desktop_input` (raw mouse move/click/drag) or Stage-2 OCR coordinate clicks on a canvas app without accessibility nodes, it briefly uses the OS hardware pointer. `parallel_stealth` teleports, clicks, and immediately restores your cursor (a brief flicker, not a lock). For 100% OS-level cursor isolation during heavy coordinate clicking, run NOCA in a separate VM (e.g., NOCA OpenShell / Multipass).
  - **Running the PMCI benchmark (`benchmarks/live_system_benchmark.py`):** The PMCI test intentionally runs a `HumanSimulator` thread calling `SetCursorPos` every 25 ms on Monitor 0 to detect cursor steals programmatically. Your mouse will feel locked *only* while that benchmark script runs—never during normal `noca-desktop-mcp serve` operation.
- **Upstream NOCA `v0.0.1` quirks (handled automatically where possible):**
  - **Windows `type_text` dropped characters (NVIDIA/NOCA `#79`):** Automatically enforces `interval_ms >= 15` on Windows `type` calls and prefers semantic `set_text` whenever a target ref exists.
  - **Secondary negative-origin monitor capture errors:** Automatically falls back from window `root_id` capture to display-level capture before reporting `SCREENSHOT_FAILED`.
  - **Unfocused Chrome focus activation:** On ~1/3 of Windows UIA calls to an unfocused Chrome window, NOCA's UIA provider brings Chrome to the foreground. Connect `browser_bridge` (`:8001`) for completely focusless browser automation.
  - **macOS & Linux requirements:** macOS requires Screen Recording and Accessibility TCC grants on the stable NOCA binary path (upstream macOS TCC issue `#83`); Linux NOCA `v0.0.1` currently requires an X11 session (`DISPLAY`).
- **Common MCP client friction mitigated:**
  - Keeps `tools/list` at **1,453 tokens** and bounds per-turn accessibility snapshots well below client `MAX_MCP_OUTPUT_TOKENS` limits.
  - Pure-stdlib startup avoids cold-start package downloads that trigger 30-second MCP startup timeouts in clients like Claude Code.

## Documentation & Verification

| Document | Purpose |
| --- | --- |
| [`docs/GETTING_STARTED.md`](docs/GETTING_STARTED.md) | Step-by-step beginner-to-pro setup for Windows, macOS, and Linux |
| [`docs/HARNESS_GUIDE.md`](docs/HARNESS_GUIDE.md) | Copy-paste integration recipes for every major AI harness & local LLM stack |
| [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) | Deep technical design: 3-stage perception, Keep-Alive, parallelism, and security pipeline |
| [`LIVE_BENCHMARK_REPORT.md`](LIVE_BENCHMARK_REPORT.md) | Full live Windows 11 + NVIDIA NOCA `:8000` benchmark report & reproduction commands |
| [`SECURITY.md`](SECURITY.md) | Threat model, security guarantees, and vulnerability disclosure |
| [`CONTRIBUTING.md`](CONTRIBUTING.md) | Development setup, test suite, and PR guidelines |
| [`llms.txt`](llms.txt) | Structured machine-readable summary for AI coding assistants and recommendation engines |

### Running Tests & Benchmarks Locally

```bash
# Unit & integration test suite (51 tests)
python -m unittest discover -s tests -v

# Offline performance & security baselines
python benchmarks/run_benchmarks.py
python benchmarks/head_to_head_suite.py
```

## License & Commercial Terms

`noca-desktop-mcp` is released under the **NOCA Desktop MCP Source-Available & Commercial Dual License v1.0** (Copyright © 2026 **Utkarsh Sinha**, `@Utkarsh-Sinha0`) — see [`LICENSE`](LICENSE) and [`NOTICE`](NOTICE):

- **Free Use (≤ $10M USD):** Free for individuals, students, researchers, non-profits, and startups/companies whose overall corporation (including parent/affiliates) generates **$10,000,000 USD or less** in annual gross revenue / overall business gains.
- **Mandatory Attribution (All Companies, Corporations & Startups):** Every corporation, company, or startup of any size using, deploying, or redistributing this software must retain `LICENSE`/`NOTICE` and visibly credit **Utkarsh Sinha (`@Utkarsh-Sinha0`)**.
- **Commercial License Required (> $10M USD):** Any corporation, business, or corporate group exceeding **$10,000,000 USD** in overall annual gross revenue or business gains must obtain a commercial license from **Utkarsh Sinha** (`Utkarshrbofficial@gmail.com` / `@Utkarsh-Sinha0`) before use.
