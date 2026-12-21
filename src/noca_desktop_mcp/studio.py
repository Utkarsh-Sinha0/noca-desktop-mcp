"""Visual Customizer Studio (`noca-desktop-mcp studio`) — zero-dependency local web UI.

Lets users visually toggle Desktop (:8000), Browser (:8001), and CLI/Terminal (:8002)
capabilities plus Security, Parallelism, Perception, and Execution settings, with
live "what happens if you change this" impact notifications and instant hot-reload
to noca-mcp.toml. Strictly bound to loopback (127.0.0.1) with per-session CSRF token.
"""

from __future__ import annotations

import json
import os
import secrets
import shutil
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from .config import PROFILES, AppConfig, ConfigManager, export_toml
from .controllers import NocaBrowserClient, NocaTerminalClient
from .schemas import filter_tools_for_capabilities
from .server import NocaMcpServer


IMPACT_RULES: dict[str, dict[str, Any]] = {
    "capabilities.desktop_enabled": {
        "true": {
            "severity": "info",
            "title": "Desktop Control (:8000) Enabled",
            "detail": "Exposes desktop_state, desktop_act, desktop_visual, desktop_input, and desktop_workflow in MCP tools/list for UIA + OCR + SoM automation.",
        },
        "false": {
            "severity": "warning",
            "title": "Desktop Control (:8000) Disabled",
            "detail": "Removes all 5 desktop_* tools from MCP tools/list and blocks direct calls with CAPABILITY_DISABLED. Only enabled Browser/Terminal tools remain active.",
        },
    },
    "capabilities.browser_enabled": {
        "true": {
            "severity": "info",
            "title": "Browser Control (:8001 CDP) Enabled",
            "detail": "Exposes browser_bridge for direct CDP DOM snapshots, navigation, and actions (with automatic DLP secret redaction and high-risk gating).",
        },
        "false": {
            "severity": "info",
            "title": "Browser Control (:8001 CDP) Disabled",
            "detail": "Removes browser_bridge from MCP tools/list and blocks direct calls with CAPABILITY_DISABLED. Saves tool-schema tokens; web tasks use Desktop UIA if enabled.",
        },
    },
    "capabilities.terminal_enabled": {
        "true": {
            "severity": "security",
            "title": "CLI / Terminal Control (:8002) Enabled",
            "detail": "Exposes terminal_exec for shell commands and filesystem read/write/list. Destructive commands stay gated by confirmation/OOB HMAC, DLP redaction, and Commit WAL.",
        },
        "false": {
            "severity": "security",
            "title": "CLI / Terminal Control (:8002) Disabled",
            "detail": "Removes terminal_exec from MCP tools/list and blocks direct calls with CAPABILITY_DISABLED. Eliminates shell/filesystem attack surface and reduces tool-schema tokens.",
        },
    },
    "security.require_oob_approval": {
        "true": {
            "severity": "security",
            "title": "Out-of-Band HMAC Approval Enabled",
            "detail": "High-risk actions (delete/pay/send/rm) CANNOT be self-approved by the LLM. Each action returns a challenge_id that you must sign via `noca-desktop-mcp approve <id>`.",
        },
        "false": {
            "severity": "warning",
            "title": "Out-of-Band HMAC Approval Disabled",
            "detail": "High-risk actions fall back to LLM confirmation flag (`confirm_high_risk=true`) if risk confirmation is enabled.",
        },
    },
    "security.dlp_secret_redaction": {
        "true": {
            "severity": "security",
            "title": "DLP Secret Redaction Enabled",
            "detail": "Automatically masks API keys, JWTs, GitHub PATs, SSNs, and Luhn credit cards across Desktop UIA, Browser snapshots, and Terminal output before sending to the LLM.",
        },
        "false": {
            "severity": "warning",
            "title": "WARNING: DLP Secret Redaction Disabled",
            "detail": "Secrets visible on screen, in browser DOM, or in terminal stdout will be sent raw to the model API.",
        },
    },
    "security.screenshot_password_blur": {
        "true": {
            "severity": "security",
            "title": "Screenshot Password Blur Enabled",
            "detail": "Automatically blurs detected password/secret input regions in screenshots before sending images to vision models.",
        },
        "false": {
            "severity": "warning",
            "title": "WARNING: Password Blur Disabled",
            "detail": "Password fields in screenshots will not be blurred before leaving your machine.",
        },
    },
    "security.prompt_injection_fencing": {
        "true": {
            "severity": "security",
            "title": "Prompt-Injection Fencing Enabled",
            "detail": "Wraps untrusted UI/DOM text in random-nonce XML tags and strips BiDi RLO spoofing characters.",
        },
        "false": {
            "severity": "warning",
            "title": "WARNING: Prompt-Injection Fencing Disabled",
            "detail": "Malicious instructions embedded in web pages or documents will reach the LLM unfenced.",
        },
    },
    "security.protect_host_harness": {
        "true": {
            "severity": "security",
            "title": "Host Harness Protection Enabled",
            "detail": "Prevents the agent from clicking, typing into, or tampering with its own host IDE/terminal/chat harness.",
        },
        "false": {
            "severity": "warning",
            "title": "WARNING: Host Harness Protection Disabled",
            "detail": "The agent will be allowed to interact with your host IDE/chat window.",
        },
    },
    "security.preset": {
        "observe": {
            "severity": "security",
            "title": "Security Preset: Observe Only",
            "detail": "Read-only observation mode. All state-mutating clicks, typing, browser actions, and terminal writes are blocked.",
        },
        "assist": {
            "severity": "info",
            "title": "Security Preset: Assist (Recommended)",
            "detail": "Allows normal UI/browser/CLI actions while gating high-risk destructive, financial, or publishing actions.",
        },
        "full": {
            "severity": "warning",
            "title": "Security Preset: Full Autonomy",
            "detail": "Permits broader autonomous actions. Keep DLP redaction and OOB HMAC approval on if running unattended.",
        },
    },
    "parallelism.mode": {
        "parallel_stealth": {
            "severity": "info",
            "title": "Parallel Stealth Mode",
            "detail": "Uses focusless semantic UIA actions so you can keep typing/mousing in other windows without cursor theft.",
        },
        "monitor_partition": {
            "severity": "info",
            "title": "Monitor Partition Mode",
            "detail": "Confines agent actions to dedicated agent monitors while keeping human monitors untouched.",
        },
        "yield_to_human": {
            "severity": "info",
            "title": "Yield to Human Mode",
            "detail": "Automatically pauses agent actions when human mouse/keyboard activity is detected.",
        },
        "exclusive": {
            "severity": "warning",
            "title": "Exclusive Mode",
            "detail": "Agent takes full foreground control of input devices during execution.",
        },
    },
    "perception.vision_enabled": {
        "true": {
            "severity": "info",
            "title": "Vision / SoM Screenshots Enabled",
            "detail": "Allows Stage-3 Set-of-Mark annotated screenshots for visual/canvas fallback (uses image tokens when called).",
        },
        "false": {
            "severity": "performance",
            "title": "Text-Only Mode (Zero Image Tokens)",
            "detail": "Disables screenshot sending; uses Semantic UIA trees + Stage-2 local OCR only (ideal for DeepSeek text-only or ultra-low cost).",
        },
    },
    "perception.delta_diff_enabled": {
        "true": {
            "severity": "performance",
            "title": "Delta-Diff Enabled (~99% Token Savings)",
            "detail": "Sends only changed UI nodes after the initial snapshot, preventing 128K context burnout on long tasks.",
        },
        "false": {
            "severity": "warning",
            "title": "Delta-Diff Disabled",
            "detail": "Sends the full UI tree on every turn, significantly increasing input token cost.",
        },
    },
    "execution.skip_post_snapshot_in_macros": {
        "true": {
            "severity": "performance",
            "title": "Fast Macro Execution Enabled (~2x Faster)",
            "detail": "Skips intermediate UIA snapshots inside multi-step macros and captures one fresh snapshot at the end.",
        },
        "false": {
            "severity": "info",
            "title": "Per-Step Macro Snapshots Enabled",
            "detail": "Captures a full UIA snapshot after every individual macro step (slower, maximum step-by-step visibility).",
        },
    },
    "execution.windows_safe_type_fallback": {
        "true": {
            "severity": "info",
            "title": "Windows Safe Typing (#79 Mitigation) Enabled",
            "detail": "Enforces >= 15ms inter-keystroke delay on Windows type_text to prevent NOCA v0.0.1 character drops/garbling.",
        },
        "false": {
            "severity": "warning",
            "title": "Windows Safe Typing Disabled",
            "detail": "Uses raw 0ms typing speed; Windows NOCA v0.0.1 may drop or reorder characters on fast type_text calls.",
        },
    },
}


def compute_change_impacts(
    current: dict[str, Any], proposed: dict[str, Any]
) -> list[dict[str, Any]]:
    """Compare current and proposed configs and return human-readable impact notices."""
    impacts: list[dict[str, Any]] = []
    for sec in ("capabilities", "security", "parallelism", "perception", "execution", "backends"):
        cur_sec = current.get(sec, {})
        new_sec = proposed.get(sec, {})
        if not isinstance(cur_sec, dict) or not isinstance(new_sec, dict):
            continue
        for key, new_val in new_sec.items():
            old_val = cur_sec.get(key)
            if old_val == new_val:
                continue
            full_key = f"{sec}.{key}"
            val_key = "true" if new_val is True else ("false" if new_val is False else str(new_val))
            rule = IMPACT_RULES.get(full_key, {}).get(val_key)
            if rule:
                impacts.append(
                    {
                        "setting": full_key,
                        "old": old_val,
                        "new": new_val,
                        "severity": rule["severity"],
                        "title": rule["title"],
                        "detail": rule["detail"],
                    }
                )
            else:
                impacts.append(
                    {
                        "setting": full_key,
                        "old": old_val,
                        "new": new_val,
                        "severity": "info",
                        "title": f"Updated {full_key}",
                        "detail": f"Changed from {old_val!r} to {new_val!r} (hot-reloaded automatically on save).",
                    }
                )
    return impacts


def _build_app_config_from_dict(base: AppConfig, patch: dict[str, Any]) -> AppConfig:
    cfg = AppConfig()
    ConfigManager._merge_dict(cfg, base.to_dict())
    ConfigManager._merge_dict(cfg, patch)
    return cfg


def _render_studio_html(csrf_token: str) -> str:
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>noca-desktop-mcp Studio — Visual Customizer</title>
<style>
  :root {{
    --bg: #0b1020; --card: #121933; --border: #243056; --text: #e8eefc;
    --muted: #93a4cc; --accent: #5b8cff; --ok: #22c55e; --warn: #f59e0b; --danger: #ef4444;
  }}
  * {{ box-sizing: border-box; }}
  body {{ margin: 0; font-family: system-ui, -apple-system, Segoe UI, Roboto, sans-serif; background: var(--bg); color: var(--text); }}
  header {{ display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 12px; padding: 16px 24px; border-bottom: 1px solid var(--border); background: #0e152b; position: sticky; top: 0; z-index: 20; }}
  .brand {{ font-weight: 700; font-size: 18px; letter-spacing: 0.2px; }}
  .brand span {{ color: var(--accent); }}
  .pills {{ display: flex; gap: 8px; flex-wrap: wrap; align-items: center; }}
  .pill {{ font-size: 12px; padding: 4px 10px; border-radius: 999px; border: 1px solid var(--border); background: var(--card); }}
  .pill.on {{ border-color: var(--ok); color: #86efac; }}
  .pill.off {{ border-color: #475569; color: var(--muted); }}
  main {{ max-width: 1220px; margin: 0 auto; padding: 20px 24px 100px; display: grid; grid-template-columns: 1fr 360px; gap: 20px; }}
  @media (max-width: 960px) {{ main {{ grid-template-columns: 1fr; }} }}
  .card {{ background: var(--card); border: 1px solid var(--border); border-radius: 14px; padding: 18px; margin-bottom: 16px; }}
  .card h2 {{ margin: 0 0 12px; font-size: 15px; text-transform: uppercase; letter-spacing: 0.8px; color: var(--muted); }}
  .cap-grid {{ display: grid; grid-template-columns: repeat(3, 1fr); gap: 12px; }}
  @media (max-width: 720px) {{ .cap-grid {{ grid-template-columns: 1fr; }} }}
  .cap-tile {{ border: 1px solid var(--border); border-radius: 12px; padding: 14px; background: #0e152b; display: flex; flex-direction: column; gap: 8px; }}
  .cap-tile.active {{ border-color: var(--accent); }}
  .cap-head {{ display: flex; justify-content: space-between; align-items: center; gap: 8px; }}
  .cap-title {{ font-weight: 600; font-size: 15px; }}
  .cap-desc {{ font-size: 12px; color: var(--muted); line-height: 1.45; }}
  .row {{ display: flex; justify-content: space-between; align-items: center; gap: 14px; padding: 10px 0; border-bottom: 1px solid #1b2547; }}
  .row:last-child {{ border-bottom: none; }}
  .row label {{ font-size: 14px; font-weight: 500; }}
  .row small {{ display: block; color: var(--muted); font-size: 12px; margin-top: 2px; }}
  select, input[type="number"] {{ background: #0b1020; color: var(--text); border: 1px solid var(--border); border-radius: 8px; padding: 6px 10px; font-size: 13px; }}
  input[type="checkbox"] {{ width: 42px; height: 22px; appearance: none; background: #334155; border-radius: 999px; position: relative; cursor: pointer; transition: background .2s; flex-shrink: 0; }}
  input[type="checkbox"]::after {{ content: ""; position: absolute; top: 3px; left: 3px; width: 16px; height: 16px; background: #fff; border-radius: 50%; transition: transform .2s; }}
  input[type="checkbox"]:checked {{ background: var(--accent); }}
  input[type="checkbox"]:checked::after {{ transform: translateX(20px); }}
  .sidebar {{ position: sticky; top: 76px; align-self: start; }}
  .impact-item {{ border-left: 3px solid var(--accent); background: #0e152b; padding: 10px 12px; border-radius: 8px; margin-bottom: 10px; font-size: 12.5px; line-height: 1.45; }}
  .impact-item.warning {{ border-left-color: var(--warn); }}
  .impact-item.security {{ border-left-color: #a855f7; }}
  .impact-item.performance {{ border-left-color: var(--ok); }}
  .impact-item strong {{ display: block; margin-bottom: 3px; font-size: 13px; }}
  .btn-row {{ display: flex; gap: 8px; flex-wrap: wrap; margin-top: 12px; }}
  button {{ cursor: pointer; border-radius: 9px; border: 1px solid var(--border); padding: 9px 14px; font-weight: 600; font-size: 13px; background: #192447; color: var(--text); }}
  button.primary {{ background: var(--accent); border-color: var(--accent); color: #fff; }}
  pre {{ background: #070b17; border: 1px solid var(--border); border-radius: 10px; padding: 12px; font-size: 11.5px; overflow: auto; max-height: 260px; color: #cbd5e1; }}
  #toast {{ position: fixed; right: 20px; bottom: 20px; max-width: 420px; background: #162044; border: 1px solid var(--accent); border-radius: 12px; padding: 12px 16px; box-shadow: 0 12px 32px rgba(0,0,0,.45); display: none; z-index: 50; font-size: 13px; line-height: 1.4; }}
</style>
</head>
<body>
<header>
  <div class="brand">noca-desktop-mcp <span>Studio</span></div>
  <div class="pills">
    <span id="pill-desktop" class="pill off">Desktop :8000</span>
    <span id="pill-browser" class="pill off">Browser :8001</span>
    <span id="pill-terminal" class="pill off">Terminal :8002</span>
    <select id="profile-select" title="Apply preset profile"></select>
    <button id="btn-apply-profile">Load Profile</button>
  </div>
</header>
<main>
  <div>
    <section class="card">
      <h2>Modular Capability Toggles</h2>
      <div class="cap-grid">
        <div class="cap-tile" id="tile-desktop">
          <div class="cap-head">
            <span class="cap-title">Desktop Control</span>
            <input type="checkbox" data-path="capabilities.desktop_enabled" />
          </div>
          <div class="cap-desc">NOCA Computer (:8000) — UIA semantic tree, focusless actions, OCR, SoM screenshots, input &amp; workflows.</div>
        </div>
        <div class="cap-tile" id="tile-browser">
          <div class="cap-head">
            <span class="cap-title">Browser Control</span>
            <input type="checkbox" data-path="capabilities.browser_enabled" />
          </div>
          <div class="cap-desc">NOCA Browser (:8001 CDP) — DOM snapshots, navigation, console &amp; tab control via <code>browser_bridge</code>.</div>
        </div>
        <div class="cap-tile" id="tile-terminal">
          <div class="cap-head">
            <span class="cap-title">CLI / Terminal</span>
            <input type="checkbox" data-path="capabilities.terminal_enabled" />
          </div>
          <div class="cap-desc">NOCA Terminal (:8002) — persistent shell execution &amp; filesystem read/write via <code>terminal_exec</code>.</div>
        </div>
      </div>
    </section>

    <section class="card">
      <h2>Security &amp; Guardrails</h2>
      <div class="row"><div><label>Security Preset</label><small>Controls default permission scope across all enabled tools.</small></div>
        <select data-path="security.preset"><option value="observe">observe (read-only)</option><option value="assist">assist (recommended)</option><option value="full">full</option></select>
      </div>
      <div class="row"><div><label>Out-of-Band HMAC Approval</label><small>Require human CLI approval (`noca-desktop-mcp approve`) for high-risk actions.</small></div><input type="checkbox" data-path="security.require_oob_approval" /></div>
      <div class="row"><div><label>DLP Secret Redaction</label><small>Mask API keys, JWTs, PATs, SSNs &amp; credit cards across Desktop, Browser &amp; CLI.</small></div><input type="checkbox" data-path="security.dlp_secret_redaction" /></div>
      <div class="row"><div><label>Screenshot Password Blur</label><small>Blur detected password fields before sending any image to a vision API.</small></div><input type="checkbox" data-path="security.screenshot_password_blur" /></div>
      <div class="row"><div><label>Prompt-Injection Fencing</label><small>Fence untrusted UI/DOM strings and strip BiDi RLO spoofing characters.</small></div><input type="checkbox" data-path="security.prompt_injection_fencing" /></div>
      <div class="row"><div><label>Protect Host Harness</label><small>Block the agent from clicking or typing into your own IDE/chat harness.</small></div><input type="checkbox" data-path="security.protect_host_harness" /></div>
    </section>

    <section class="card">
      <h2>Parallelism, Perception &amp; Performance</h2>
      <div class="row"><div><label>Parallelism Mode</label><small>How the agent coexists with your mouse and keyboard.</small></div>
        <select data-path="parallelism.mode"><option value="parallel_stealth">parallel_stealth</option><option value="monitor_partition">monitor_partition</option><option value="yield_to_human">yield_to_human</option><option value="exclusive">exclusive</option></select>
      </div>
      <div class="row"><div><label>Vision / SoM Screenshots</label><small>Turn OFF for 0-image-token text-only models (e.g. DeepSeek text).</small></div><input type="checkbox" data-path="perception.vision_enabled" /></div>
      <div class="row"><div><label>Delta-Diff Compression</label><small>Send only changed UI nodes after turn 1 (~99% token reduction).</small></div><input type="checkbox" data-path="perception.delta_diff_enabled" /></div>
      <div class="row"><div><label>Skip Post-Snapshot in Macros</label><small>~2x faster multi-step macros; snapshots once at the end.</small></div><input type="checkbox" data-path="execution.skip_post_snapshot_in_macros" /></div>
      <div class="row"><div><label>Windows Safe Typing (#79 Mitigation)</label><small>Enforce &gt;= 15ms keystroke interval on Windows type_text.</small></div><input type="checkbox" data-path="execution.windows_safe_type_fallback" /></div>
      <div class="row"><div><label>Rate Limit (actions / min)</label><small>Circuit-breaker throttle per minute.</small></div><input type="number" min="10" max="600" data-path="execution.rate_limit_actions_per_min" /></div>
    </section>
  </div>

  <aside class="sidebar">
    <section class="card">
      <h2>Live Impact Preview</h2>
      <div id="active-tools-summary" style="font-size:12px;color:var(--muted);margin-bottom:10px;"></div>
      <div id="impact-list"><div class="impact-item"><strong>No pending changes</strong>Toggle any switch to preview exactly what will change before saving.</div></div>
      <div class="btn-row">
        <button class="primary" id="btn-save">Save &amp; Hot-Reload</button>
        <button id="btn-copy">Copy TOML</button>
      </div>
      <div id="save-status" style="font-size:12px;color:var(--ok);margin-top:8px;"></div>
    </section>
    <section class="card">
      <h2>Generated noca-mcp.toml</h2>
      <pre id="toml-preview"></pre>
    </section>
  </aside>
</main>
<div id="toast"></div>
<script>
const CSRF = {json.dumps(csrf_token)};
let BASE_CFG = null;
let DRAFT_CFG = null;
let PROFILES = {{}};
let IMPACT_RULES = {{}};

function getPath(obj, path) {{
  return path.split('.').reduce((a, k) => (a ? a[k] : undefined), obj);
}}
function setPath(obj, path, val) {{
  const parts = path.split('.');
  let cur = obj;
  for (let i = 0; i < parts.length - 1; i++) {{
    cur = cur[parts[i]] = cur[parts[i]] || {{}};
  }}
  cur[parts[parts.length - 1]] = val;
}}
function showToast(title, detail) {{
  const el = document.getElementById('toast');
  el.innerHTML = '<strong>' + title + '</strong><br/>' + detail;
  el.style.display = 'block';
  clearTimeout(window.__toastTimer);
  window.__toastTimer = setTimeout(() => {{ el.style.display = 'none'; }}, 5200);
}}
function syncInputsFromDraft() {{
  document.querySelectorAll('[data-path]').forEach(el => {{
    const val = getPath(DRAFT_CFG, el.dataset.path);
    if (el.type === 'checkbox') el.checked = Boolean(val);
    else if (el.type === 'number') el.value = val ?? 120;
    else el.value = val ?? '';
  }});
  ['desktop', 'browser', 'terminal'].forEach(k => {{
    const tile = document.getElementById('tile-' + k);
    tile.classList.toggle('active', Boolean(DRAFT_CFG.capabilities[k + '_enabled']));
  }});
}}
async function refreshPreview(changedPath, newVal) {{
  const res = await fetch('/api/preview', {{
    method: 'POST',
    headers: {{ 'Content-Type': 'application/json', 'X-Studio-Token': CSRF }},
    body: JSON.stringify(DRAFT_CFG),
  }});
  const data = await res.json();
  document.getElementById('toml-preview').textContent = data.toml || '';
  document.getElementById('active-tools-summary').textContent =
    'Active MCP tools (' + data.active_tools.length + '): ' + data.active_tools.join(', ');
  const list = document.getElementById('impact-list');
  if (!data.impacts || data.impacts.length === 0) {{
    list.innerHTML = '<div class="impact-item"><strong>No pending changes</strong>Matches your currently saved noca-mcp.toml.</div>';
  }} else {{
    list.innerHTML = data.impacts.map(it =>
      '<div class="impact-item ' + it.severity + '"><strong>' + it.title + '</strong>' + it.detail + '</div>'
    ).join('');
  }}
  if (changedPath) {{
    const key = newVal === true ? 'true' : (newVal === false ? 'false' : String(newVal));
    const rule = (IMPACT_RULES[changedPath] || {{}})[key];
    if (rule) showToast(rule.title, rule.detail);
  }}
}}
async function init() {{
  const res = await fetch('/api/state');
  const st = await res.json();
  BASE_CFG = JSON.parse(JSON.stringify(st.config));
  DRAFT_CFG = JSON.parse(JSON.stringify(st.config));
  PROFILES = st.profiles || {{}};
  IMPACT_RULES = st.impact_rules || {{}};

  const sel = document.getElementById('profile-select');
  sel.innerHTML = Object.keys(PROFILES).map(p => '<option value="' + p + '">' + p + '</option>').join('');
  document.getElementById('pill-desktop').className = 'pill ' + (st.controllers.computer_8000 ? 'on' : 'off');
  document.getElementById('pill-browser').className = 'pill ' + (st.controllers.browser_8001 ? 'on' : 'off');
  document.getElementById('pill-terminal').className = 'pill ' + (st.controllers.terminal_8002 ? 'on' : 'off');

  syncInputsFromDraft();
  await refreshPreview();

  document.querySelectorAll('[data-path]').forEach(el => {{
    el.addEventListener('change', async () => {{
      const val = el.type === 'checkbox' ? el.checked : (el.type === 'number' ? Number(el.value) : el.value);
      setPath(DRAFT_CFG, el.dataset.path, val);
      syncInputsFromDraft();
      await refreshPreview(el.dataset.path, val);
    }});
  }});

  document.getElementById('btn-apply-profile').addEventListener('click', async () => {{
    const p = PROFILES[sel.value] || {{}};
    Object.keys(p).forEach(sec => {{
      DRAFT_CFG[sec] = Object.assign({{}}, DRAFT_CFG[sec] || {{}}, p[sec]);
    }});
    syncInputsFromDraft();
    await refreshPreview();
    showToast('Loaded Profile: ' + sel.value, 'Review the Live Impact Preview on the right, then click Save & Hot-Reload.');
  }});

  document.getElementById('btn-save').addEventListener('click', async () => {{
    const res = await fetch('/api/save', {{
      method: 'POST',
      headers: {{ 'Content-Type': 'application/json', 'X-Studio-Token': CSRF }},
      body: JSON.stringify(DRAFT_CFG),
    }});
    const out = await res.json();
    if (out.ok) {{
      BASE_CFG = JSON.parse(JSON.stringify(DRAFT_CFG));
      document.getElementById('save-status').textContent = 'Saved to ' + out.saved_path + ' (hot-reloaded).';
      showToast('Configuration Saved', 'Written atomically to ' + out.saved_path + '. Running MCP servers hot-reload automatically.');
      await refreshPreview();
    }} else {{
      showToast('Save Failed', out.error || 'Unknown error');
    }}
  }});

  document.getElementById('btn-copy').addEventListener('click', async () => {{
    await navigator.clipboard.writeText(document.getElementById('toml-preview').textContent);
    showToast('Copied TOML', 'Configuration copied to clipboard.');
  }});
}}
init();
</script>
</body>
</html>
"""


def create_studio_server(
    *,
    config_path: str | Path = "noca-mcp.toml",
    host: str = "127.0.0.1",
    port: int = 8787,
    profile: str | None = None,
) -> tuple[ThreadingHTTPServer, str, str]:
    """Create (without blocking) the loopback Visual Customizer Studio HTTP server."""
    if host not in {"127.0.0.1", "localhost", "::1"}:
        raise ValueError("Studio UI must bind strictly to loopback (127.0.0.1 / localhost / ::1).")

    target_path = Path(config_path)
    csrf_token = secrets.token_urlsafe(24)
    cfg_mgr = ConfigManager(
        config_path=str(target_path) if target_path.exists() else None,
        profile=profile,
    )
    probe_srv = NocaMcpServer(cfg_mgr)

    class _StudioHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def _send(self, code: int, content_type: str, body: bytes) -> None:
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _send_json(self, code: int, obj: dict[str, Any]) -> None:
            self._send(code, "application/json; charset=utf-8", json.dumps(obj).encode("utf-8"))

        def _check_csrf(self) -> bool:
            return secrets.compare_digest(self.headers.get("X-Studio-Token", ""), csrf_token)

        def do_GET(self) -> None:
            if self.path in {"/", "/index.html"}:
                self._send(200, "text/html; charset=utf-8", _render_studio_html(csrf_token).encode("utf-8"))
                return
            if self.path == "/api/state":
                cur = cfg_mgr.reload(force=True)
                comp_h = probe_srv.backend.health()
                br_h = NocaBrowserClient(lambda: cur).health()
                tr_h = NocaTerminalClient(lambda: cur).health()
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "config_path": str(target_path),
                        "config": cur.to_dict(),
                        "profiles": PROFILES,
                        "impact_rules": IMPACT_RULES,
                        "active_tools": [t["name"] for t in filter_tools_for_capabilities(cur.capabilities)],
                        "controllers": {
                            "computer_8000": bool(isinstance(comp_h, dict) and comp_h.get("ok")),
                            "browser_8001": bool(br_h.get("ok")),
                            "terminal_8002": bool(tr_h.get("ok")),
                        },
                    },
                )
                return
            self._send_json(404, {"ok": False, "error": "NOT_FOUND"})

        def do_POST(self) -> None:
            if not self._check_csrf():
                self._send_json(403, {"ok": False, "error": "INVALID_CSRF_TOKEN"})
                return
            length = int(self.headers.get("Content-Length", "0") or "0")
            if length > 512 * 1024:
                self._send_json(413, {"ok": False, "error": "PAYLOAD_TOO_LARGE"})
                return
            raw = self.rfile.read(length) if length else b"{}"
            try:
                proposed_dict = json.loads(raw.decode("utf-8"))
            except Exception as exc:
                self._send_json(400, {"ok": False, "error": f"INVALID_JSON: {exc}"})
                return

            cur = cfg_mgr.reload(force=True)
            proposed_cfg = _build_app_config_from_dict(cur, proposed_dict)
            impacts = compute_change_impacts(cur.to_dict(), proposed_cfg.to_dict())
            toml_text = export_toml(proposed_cfg)
            active_tools = [t["name"] for t in filter_tools_for_capabilities(proposed_cfg.capabilities)]

            if self.path == "/api/preview":
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "impacts": impacts,
                        "toml": toml_text,
                        "active_tools": active_tools,
                    },
                )
                return

            if self.path == "/api/save":
                target_path.parent.mkdir(parents=True, exist_ok=True)
                backup_path = None
                if target_path.exists():
                    backup_path = target_path.with_name(f"{target_path.name}.{time.time_ns()}.bak")
                    shutil.copyfile(target_path, backup_path)
                tmp = target_path.with_name(f".{target_path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
                tmp.write_text(toml_text, encoding="utf-8")
                os.replace(tmp, target_path)
                cfg_mgr._config_path = target_path
                cfg_mgr.reload(force=True)
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "saved_path": str(target_path),
                        "backup_path": str(backup_path) if backup_path else None,
                        "impacts": impacts,
                        "active_tools": active_tools,
                    },
                )
                return

            self._send_json(404, {"ok": False, "error": "NOT_FOUND"})

    httpd = ThreadingHTTPServer((host, port), _StudioHandler)
    actual_port = httpd.server_address[1]
    url = "http" + f"://{host}:{actual_port}"
    return httpd, url, csrf_token


def run_studio(
    *,
    config_path: str | Path = "noca-mcp.toml",
    host: str = "127.0.0.1",
    port: int = 8787,
    profile: str | None = None,
    open_browser: bool = True,
) -> int:
    httpd, url, _ = create_studio_server(
        config_path=config_path, host=host, port=port, profile=profile
    )
    print(f"noca-desktop-mcp Studio running at {url} (config: {config_path})", flush=True)
    if open_browser:
        try:
            webbrowser.open(url)
        except Exception:
            pass
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
    return 0
