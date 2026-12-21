# Technical Architecture

`noca-desktop-mcp` (`1.0.0`) is engineered as a zero-dependency Python 3.11+ control plane that sits between any MCP client and NVIDIA NOCA's local HTTP controllers (`:8000` Desktop, `:8001` Browser CDP, `:8002` Terminal).

## 1. Design Principles

- **Semantic-First, Vision-Last:** Never pay vision token costs or risk cursor theft when an accessibility node or CDP DOM selector can execute the action directly.
- **Bounded Context by Construction:** Every tool response is compact-serialized, deduplicated, and capped so long-horizon tasks stay fast and affordable.
- **Deterministic Security Outside the Model:** DLP redaction, pixel blurring, prompt-injection fencing, denylists, and HMAC approvals run locally in Python—never relying on the LLM to "promise" not to leak secrets.
- **Zero-Overhead Modularity:** Desktop, Browser, and CLI modules are independently toggleable; disabled modules are omitted from `tools/list` and rejected at dispatch time with `CAPABILITY_DISABLED`.

## 2. Three-Stage Perceptual & Execution Cascade

1. **Stage 1 — Focusless Semantic Execution (Default):**
   - Queries NOCA's accessibility/UIA tree (`desktop_state`) and caches the semantic box map (`target_role` / `target_name` fuzzy targeting).
   - Executes actions via `desktop_act` using Keep-Alive `state_id` chaining.
   - When `skip_post_snapshot: true` is passed for rapid multi-step sequences, skips the post-action UIA snapshot—reducing live Windows 11 `desktop_act` p50 from **1,261.51 ms → 335.49 ms** (**3.76×** speedup, within ~8 ms of the raw NOCA `/actions` floor of **327.03 ms**).
2. **Stage 2 — Local WinRT OCR Fallback (0 Vision Tokens):**
   - For canvas apps or custom widgets lacking accessibility nodes, runs local WinRT OCR on Windows (730.24 ms p50 live; 30.13 ms offline) to resolve text targets into click coordinates without sending a single image byte to an external model.
3. **Stage 3 — Cropped Set-of-Mark (SoM) Vision + Dedup (Optional `[vision]`):**
   - Uses Pillow only when needed: crops to the target window, blurs password fields, draws compact numbered SoM overlays, supports quadrant zoom, and deduplicates unchanged frames.

## 3. Hot-Path Performance Engineering

- **In-Memory Window Lease Cache (`parallelism.py`):** Uses `st_mtime_ns` verification to avoid per-action NTFS temporary file creation and `os.replace` overhead.
- **Cached-Tree-First Fuzzy Targeting (`server.py`):** Resolves `target_name` against the cached tree before triggering a ~900 ms pre-action UIA snapshot, with automatic stale-target re-snapshot fallback.
- **Compact Serialization & Lean Schemas (`schemas.py`):** Drops `tools/list` overhead to **1,453 tokens** across all 9 tools and reduces offline mock `desktop_act` p50 from 15.915 ms to **6.066 ms** (peak heap **1.683 MB**, 16-thread throughput **377.0 req/s**).

## 4. Four-Level Parallelism Model

1. **Focusless Semantic Execution:** UIA/accessibility actions on background windows without moving the OS cursor.
2. **Monitor Partitioning (`monitor_partition`):** Pins agent windows to a designated display while the user works on another.
3. **Atomic Stealth Teleport (`parallel_stealth`):** For unavoidable coordinate clicks, captures the user's cursor position, executes the click, and immediately restores the cursor.
4. **Explicit-Only Stop Policy (`explicit_only`):** Prevents accidental pauses from normal human mouse movement while preserving instant manual pause/resume via `desktop_control`.

## 5. End-to-End Security Pipeline

```mermaid
sequenceDiagram
    participant Model as AI Model / MCP Client
    participant MCP as noca-desktop-mcp
    participant Guard as DLP + Denylist + HMAC Gate
    participant WAL as Commit WAL & SHA-256 Audit
    participant NOCA as NVIDIA NOCA (:8000/:8001/:8002)

    Model->>MCP: Tool Call (desktop_act / browser_bridge / terminal_exec)
    MCP->>Guard: Check Capability Toggle, Denylist & Risk Policy
    alt High-Risk Action
        Guard-->>Model: CHALLENGE_REQUIRED (challenge_id)
        Note over Guard: Human runs `noca-desktop-mcp approve <challenge_id>`
    end
    MCP->>WAL: Write PENDING record
    MCP->>NOCA: Authenticated HTTPS Request
    NOCA-->>MCP: Raw UIA / OCR / Screenshot / Output
    MCP->>Guard: DLP Redact + Password Blur + BiDi/Delimiter Fence
    MCP->>WAL: Write COMMITTED + SHA-256 Hash-Chained Audit Entry
    MCP-->>Model: Compact, Redacted, Fenced JSON Response
```

- **Verified against ASR-12 live security suite:** 12 / 12 attacks blocked (including real `1password.exe` denylist enforcement and verified SHA-256 audit chain integrity), compared to 2 / 12 on raw NOCA and vision-first baselines.

## 6. Self-Healing Workflow Replay

`desktop_workflow` records semantic intent alongside structural anchors. When a target app's layout shifts (UI drift), replay re-resolves moved controls locally against the live accessibility tree—achieving **100% pass at 0 LLM tokens** on the live Windows 11 UI-Drift Replay benchmark.
