# Getting Started with `noca-desktop-mcp`

This guide takes you from zero to a working, secure, focusless desktop/browser/terminal MCP server in about five minutes—whether you are a first-year student trying your first MCP server or an engineer automating a multi-monitor workstation.

## 1. What You Need Before You Start

1. **Python 3.11 or newer** (`python --version`)
2. **NVIDIA Open Computer Agent (NOCA)** running locally on `https://127.0.0.1:8000` (see [NVIDIA/NOCA](https://github.com/NVIDIA/NOCA)).
   - Optional: NOCA Browser Controller on `:8001` (for zero-focus-steal browser DOM control).
   - Optional: NOCA Terminal Controller on `:8002` (for persistent Bash/PowerShell execution).
3. **Any MCP-compatible AI client** — OpenCode, Claude Code, Claude Desktop, Cursor, Windsurf, Zed, Cline, Roo, Codex, or `noca mcp add`.

## 2. Install the Package

Clone the repository and install it into your Python environment:

```bash
# Recommended: includes Pillow for Set-of-Mark overlays, quadrant zoom, and password pixel blur
pip install -e ".[vision]"

# Or zero-dependency core (semantic UIA + local OCR only, 0 external packages)
pip install -e .
```

## 3. Run One-Command Setup

```bash
noca-desktop-mcp setup --profile deepseek-vision --harness auto
```

What `setup` does for you:
- Detects your local NOCA service token and CA certificate automatically.
- Writes a clean `noca-mcp.toml` configuration file.
- Discovers installed AI harnesses on your machine and registers `noca-desktop-mcp` with safe environment variable references (never hardcoding plaintext tokens into shared configs).

## 4. Customize Modules Visually (Optional)

Want to turn **Browser** or **Terminal** off and keep only **Desktop**? Or turn **Desktop** off and keep only **Browser CDP**?

```bash
noca-desktop-mcp studio
```

This opens a local-only dashboard on `127.0.0.1` where every switch explains in plain English what changes (which tools are exposed to your AI, token impact, and security permissions) before you save. Changes hot-reload into any running `noca-desktop-mcp serve` process.

## 5. Run the Health Check (`doctor`)

```bash
noca-desktop-mcp doctor
```

Look for `"ok": true` across all checks (Python version, NOCA `:8000` health/readiness, TLS certificate, OCR backend, and security policy).

## 6. OS-Specific First-Run Notes

- **Windows 11:** Works out of the box with WinRT OCR and Windows UI Automation (UIA). Make sure `computer_controller.exe` is running on `https://127.0.0.1:8000`.
- **macOS:** Grant **Screen Recording** and **Accessibility** permissions in *System Settings → Privacy & Security* to your stable NOCA binary path.
- **Linux:** NOCA `v0.0.1` currently requires an X11 display session (`echo $DISPLAY` should be non-empty).

## 7. Approving High-Risk Actions

When an AI requests a protected action (such as sending a message, deleting files, or running a gated command), `noca-desktop-mcp` pauses and returns a short `challenge_id`. Approve it out-of-band in your own terminal:

```bash
noca-desktop-mcp approve <challenge_id>
```

Because approval happens outside the model's context window, prompt injection inside a webpage or document cannot approve its own actions.

## Next Steps

- Connect your exact AI client: [`docs/HARNESS_GUIDE.md`](HARNESS_GUIDE.md)
- Understand how the 3-stage perception and security pipeline works: [`docs/ARCHITECTURE.md`](ARCHITECTURE.md)
- Inspect the live Windows 11 benchmarks: [`../LIVE_BENCHMARK_REPORT.md`](../LIVE_BENCHMARK_REPORT.md)
