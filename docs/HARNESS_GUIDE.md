# Harness & Model Integration Guide

`noca-desktop-mcp` speaks standard **Model Context Protocol (MCP)** over stdio with a compact **1,453-token** `tools/list` schema and sub-second pure-Python startup. It works across every major coding harness and model API.

## Automatic Attachment (Fastest)

```bash
# Auto-detect all installed harnesses
noca-desktop-mcp attach --auto

# Or attach a single harness with a tuned model profile
noca-desktop-mcp attach --harness opencode --profile gemini-neon
noca-desktop-mcp attach --harness claude-code --profile claude-frontier
noca-desktop-mcp attach --harness cursor --profile deepseek-vision
noca-desktop-mcp attach --harness windsurf --profile deepseek-vision
noca-desktop-mcp attach --harness zed --profile deepseek-vision
noca-desktop-mcp attach --harness cline --profile deepseek-vision
```

## Universal Manual Configuration

If your client uses a standard `mcpServers` JSON block (Claude Desktop, Claude Code, Cursor, Windsurf, Cline, Roo, Codex, or custom harnesses):

```json
{
  "mcpServers": {
    "noca-desktop": {
      "command": "noca-desktop-mcp",
      "args": ["serve", "--config", "/absolute/path/to/noca-mcp.toml"],
      "env": {
        "NOCA_SERVICE_TOKEN": "${NOCA_SERVICE_TOKEN}"
      }
    }
  }
}
```

### OpenCode (`opencode.json`)

```json
{
  "$schema": "https://opencode.ai/config.json",
  "mcp": {
    "noca-desktop": {
      "type": "local",
      "command": ["noca-desktop-mcp", "serve", "--config", "/absolute/path/to/noca-mcp.toml"],
      "environment": {
        "NOCA_SERVICE_TOKEN": "{env:NOCA_SERVICE_TOKEN}"
      }
    }
  }
}
```

### NVIDIA NOCA CLI

Register `noca-desktop-mcp` directly inside NVIDIA NOCA's CLI:

```bash
noca mcp add noca-desktop -- noca-desktop-mcp serve --config /absolute/path/to/noca-mcp.toml
```

## Recommended Model + Profile Pairings

| Model / Stack | Recommended Profile | Why |
| --- | --- | --- |
| **Local Ollama / vLLM / text-only DeepSeek** | `deepseek-text` | Disables screenshot encoding completely (**0 image bytes**); relies on semantic UIA + local WinRT OCR. |
| **DeepSeek Vision / Qwen-VL / GPT-4o / GPT-5+** | `deepseek-vision` | Semantic-first with 1280px window-cropped Set-of-Mark screenshots, quadrant zoom, and frame dedup. |
| **Gemini (2.5 / 3 / 4 Neon)** | `gemini-neon` | Matches Gemini's 768×768 vision tile grid (`1536px` max edge) + micro-macro batching. |
| **Claude (Sonnet / Opus via Claude Code)** | `claude-frontier` | Full semantic + 1600px SoM vision while staying far below Claude Code's `MAX_MCP_OUTPUT_TOKENS` limit. |
| **Voice agents / rapid scripts** | `voice-fast` | Compact trees + shorter settle timers + Keep-Alive `skip_post_snapshot`. |
| **Security-strict / read-only auditing** | `enterprise-locked` | Read-only `observe` preset, strict DLP, mandatory out-of-band HMAC approvals, 500-entry audit ring. |

## Why It Avoids Common MCP Client Failures

- **No 30-second startup timeout:** Zero third-party dependencies in the core server means Python starts in milliseconds rather than downloading wheels via `uvx` at startup.
- **No `MAX_MCP_OUTPUT_TOKENS` truncation:** Accessibility trees are pruned, deduplicated, and compact-JSON serialized (`separators=(",", ":")`), keeping a 40-turn workflow at **5,956** final context tokens instead of hundreds of thousands.
