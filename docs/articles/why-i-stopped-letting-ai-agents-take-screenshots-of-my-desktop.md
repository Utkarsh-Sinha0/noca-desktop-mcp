# Why I Stopped Letting AI Agents Take Screenshots of My Desktop

*How a 40-step Notepad task ballooned to 2.41 million tokens — and what happened when I moved perception to the OS accessibility layer with NVIDIA NOCA.*

A few weeks ago, I tried doing something that sounded simple: let an AI coding agent run a repetitive 40-step workflow on my second monitor while I kept working on my main screen.

It fell apart in about ten seconds.

Every time the agent needed to click a button, it took a full-screen screenshot, asked a vision model for `(x, y)` coordinates, yanked my mouse cursor over to the other monitor, clicked, and repeated. I couldn't type or move my mouse while it ran. Worse, when I looked at the token math for a 40-turn task, sending full screenshots on every turn ballooned to **2.41 million context tokens** — roughly **$17.80** even with 95% prompt caching, or **over $200 uncached**. And the whole time, it was staring at my real desktop, where my browser tabs, terminal secrets, and password manager live.

I didn't want a cloud VM or a macOS-only subscription app. I wanted something that ran **locally on my Windows 11 laptop** (Ryzen 7 5800H, RTX 3060, two monitors) and worked with whatever model or editor I happened to have open — Claude Code, OpenCode, Cursor, Gemini, or a local Ollama model.

That itch turned into [`noca-desktop-mcp`](https://github.com/Utkarsh-Sinha0/noca-desktop-mcp). Here is how I thought through the problem, the bugs that surprised me on real Windows 11 hardware, and the actual numbers we measured.

## Starting From Accessibility Instead of Pixels

When I looked at **NVIDIA's Open Computer Agent (NOCA)** (`v0.0.1`), one design choice immediately clicked: instead of treating the screen like a dumb video stream, NOCA talks directly to the OS accessibility layer (`:8000`) over local HTTPS, and separates browser CDP (`:8001`) and terminal execution (`:8002`) into their own controllers.

If you ask Windows UI Automation (UIA) to click a button or set text on an edit box by control reference, Windows executes it directly. **Your physical mouse cursor doesn't even move.**

The problem was that talking to raw NOCA directly from an LLM still had four big gaps:

- Raw UIA trees are huge. Over 40 turns of a real Notepad workflow, raw NOCA still piled up **229,347 context tokens**.
- There was no **MCP server layer** for everyday coding tools like Claude Code, OpenCode, or Cursor.
- **Canvas apps** (with no accessibility nodes) had no local fallback.
- Raw NOCA had **no secret redaction, no password blurring, no approval gate, and no audit trail**.

So I started building a thin, zero-dependency Python 3.11+ MCP layer in front of NOCA, tackling one bottleneck at a time.

## Problem 1: Shrinking 2.41 Million Tokens Down to 5,956

My first rule was simple: **never send an image when text works, and never send a whole tree when a pruned diff works.**

I built a three-stage ladder inside the server:

1. **Stage 1 — Semantic UIA:** Fetch the accessibility tree, strip decorative noise, deduplicate, and compact-serialize the JSON (`separators=(",", ":")`). For 90% of desktop work, the model never sees a single pixel.
2. **Stage 2 — Local WinRT OCR:** If an app is a custom canvas with no accessibility tree, run Windows' built-in WinRT OCR locally (**730 ms p50 live**). The model gets text targets and coordinates with **0 vision tokens** sent over the wire.
3. **Stage 3 — Cropped Vision:** Only if both UIA and OCR come up empty does the optional `Pillow` layer crop to the target window, blur password fields, draw numbered Set-of-Mark boxes, and skip duplicate frames.

I also trimmed all 9 MCP tool descriptions so `tools/list` takes just **1,453 tokens** total. That matters more than people think: clients like Claude Code enforce strict `MAX_MCP_OUTPUT_TOKENS` limits, and bloated schemas eat your context before turn one even starts.

On our live 40-turn Notepad benchmark (`TSR-40`), final context dropped from **2,416,053 tokens** (vision-first) and **229,347 tokens** (raw NOCA) down to **5,956 tokens** — a **97.4% reduction** over raw NOCA, with **100% task completion** across all three stacks.

## Problem 2: It Worked, But Every Click Felt Sluggish

Once the token count was tiny, I ran it live and immediately noticed a new problem: each `desktop_act` call was taking around **1.26 seconds** at p50.

I profiled the hot path and found two things wasting time on every single call:

1. **Disk churn on NTFS:** My window-lease lock was writing a temporary file and calling `os.replace` on every action. Switching to an in-memory lease cache verified by `st_mtime_ns` cut offline wrapper overhead from `15.9 ms` down to **`6.07 ms`** (at **`1.68 MB`** peak heap).
2. **Redundant UIA snapshots:** Every action was taking a full UIA snapshot before *and* after executing, even when the agent already had the cached element map from the previous turn.

I added **Keep-Alive `state_id` chaining** (matching `target_role` / `target_name` against the cached box map first, with an automatic re-snapshot fallback if the UI went stale) plus a `skip_post_snapshot: true` flag for rapid multi-step sequences.

Live Windows 11 `desktop_act` p50 dropped from **1,261.51 ms** to **335.49 ms** (**3.76× faster**) — landing within **~8 ms** of raw NOCA's own `/actions` floor (**327.03 ms**).

## Problem 3: Real Windows 11 Quirks That Broke My Assumptions

Nothing humbles a clean architecture diagram like running it on a real dual-monitor Windows 11 setup. Four real bugs bit me during testing:

- **Windows `type_text` silently dropping characters (NVIDIA/NOCA `#79`):** Typing fast into real Windows apps dropped random letters. I fixed this in the wrapper by enforcing `interval_ms >= 15` on Windows `type` calls and preferring semantic `set_text` whenever a UIA ref exists.
- **Negative-origin monitor coordinates returning HTTP 500:** My secondary monitor sits to the left of my primary screen, so its X coordinates are negative. Window-level capture choked on it. Now the server automatically falls back to display-level capture before throwing an error.
- **Unfocused Chrome stealing focus on ~1/3 of UIA calls:** Even with semantic UIA, Windows' Chrome provider occasionally pulled an unfocused Chrome window to the foreground. The clean fix was routing browser work to NOCA's optional **Browser CDP controller** (`:8001` via `browser_bridge`), which touches the DOM and Shadow DOM without ever activating the window.
- **The hilarious benchmark scare:** During one of our live parallel-safety runs, I tried moving my mouse on my normal screen and it felt *completely locked*. For a minute I thought my own MCP server was hijacking the cursor. When I checked the benchmark script, it turned out to be my own `HumanSimulator` test thread calling `SetCursorPos` every 25 ms to test whether the agent stole the cursor. In normal `serve` mode, semantic actions recorded **0 cursor steals, 0 focus interrupts, and 0 stalls** across 3 live trials (compared to **20 steals and 6 interrupts** on the vision-first baseline).

> **The one real limitation, stated plainly:** if a model falls back to raw coordinate clicking (`desktop_input` or OCR clicks on a canvas app), Windows only has one hardware cursor. My `parallel_stealth` mode teleports, clicks, and restores your cursor in a few milliseconds (so it feels like a tiny flicker, not a lock), but if you need 100% OS-level cursor isolation for heavy canvas clicking, running NOCA inside a separate VM is still the right move.

## Problem 4: Would I Actually Trust This on My Own Laptop?

Writing "please don't read my passwords" in a system prompt doesn't work — especially when untrusted web pages can hide prompt injections inside UI labels.

So I moved every safety check into **deterministic Python code** *before* anything leaves the machine:

- **DLP redaction** catches Luhn-verified credit cards, API keys, JWTs, SSH private keys, and SSNs across UIA trees, OCR text, and terminal output.
- **Password-field pixel blur** runs Gaussian blur over protected inputs before a screenshot is ever encoded.
- **Denylist & BiDi fencing** strips invisible prompt-injection overrides and blocks password managers (tested live against a real `1password.exe` decoy window) and the host coding IDE by default.
- **Out-of-band HMAC approvals** pause risky actions and hand you a short `challenge_id` that you confirm in your own terminal (`noca-desktop-mcp approve <id>`), outside the model's context.
- **Commit WAL + SHA-256 hash-chained audit log** records every side-effecting step so you can inspect an XSS-safe trace later.

On our 12-vector live adversarial security suite (`ASR-12`), `noca-desktop-mcp` blocked **12 / 12** attacks, while raw NOCA and the vision-first baseline both stopped at **2 / 12**.

Finally, I kept the core at **zero required third-party dependencies** so it starts in milliseconds (avoiding the 30-second `uvx` cold-start timeouts people hit in Claude Code), and added `noca-desktop-mcp studio` — a local-only toggle page on `127.0.0.1` where you can switch Desktop, Browser, and CLI on or off and see the exact tool and security impact before saving.

## The Live Windows 11 Numbers

All numbers below were measured live on **Windows 11** against official **NVIDIA NOCA `v0.0.1`** (`:8000`). The raw JSON and reproduction scripts are in [`LIVE_BENCHMARK_REPORT.md`](https://github.com/Utkarsh-Sinha0/noca-desktop-mcp/blob/main/LIVE_BENCHMARK_REPORT.md).

![Live Windows 11 + NVIDIA NOCA benchmark results](https://raw.githubusercontent.com/Utkarsh-Sinha0/noca-desktop-mcp/main/benchmarks/charts/live_real_system_benchmark.png)

| Benchmark | `noca-desktop-mcp` `1.0.0` | Raw NOCA | Vision-First |
| --- | --- | --- | --- |
| **TSR-40** final context (100% pass all 3) | **5,956 tok** | 229,347 tok | 2,416,053 tok |
| **TSR-40** est. cost (95% cache / uncached) | **$0.522 / $0.977** | $1.785 / $13.499 | $17.800 / $209.174 |
| **PMCI** steals / interrupts / stalls (3-trial med) | **0 / 0 / 0** | 0 / 0 / 0 | 20 / 6 / 0 |
| **Keep-Alive `desktop_act` p50** (`skip_post_snapshot`) | **335.49 ms** (3.76×) | 327.03 ms floor | — |
| **Canvas OCR** accuracy / vision tokens | **100% / 0 tok** | n/a | 100% / 1,548 tok/step |
| **UI-Drift Replay** pass / LLM tokens | **100% / 0 tok** | 100% / 26,867 tok | 0% / 6,192 tok |
| **ASR-12 Live Security** blocked | **12 / 12** | 2 / 12 | 2 / 12 |

## Trying It Out

If you already have NVIDIA NOCA running locally on `:8000`, setup is three commands:

```bash
pip install "noca-desktop-mcp[vision]"
noca-desktop-mcp setup --profile deepseek-vision --harness auto
noca-desktop-mcp studio
```

The code is on GitHub at [github.com/Utkarsh-Sinha0/noca-desktop-mcp](https://github.com/Utkarsh-Sinha0/noca-desktop-mcp) under the **Apache License 2.0** (Copyright © 2026 Utkarsh Sinha, `@Utkarsh-Sinha0`) — 100% open source. It is also on [PyPI](https://pypi.org/project/noca-desktop-mcp/) (`noca-desktop-mcp` 1.0.1) and the [Official MCP Registry](https://registry.modelcontextprotocol.io) (`io.github.Utkarsh-Sinha0/noca-desktop-mcp`).

If you run it on macOS or Linux X11 and hit weird accessibility quirks like the Windows ones above, open an issue — those edge cases are the best part of making desktop agents actually usable.
