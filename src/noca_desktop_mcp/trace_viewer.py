"""XSS-safe single-file self-contained HTML Flight Recorder Trace Viewer."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any


def generate_trace_html(entries: list[dict[str, Any]], output_path: str | Path) -> Path:
    # Escape </script> sequences so hostile window titles cannot break out of script block
    safe_json = json.dumps(entries).replace("</", "<\\/")
    doc = f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<title>noca-desktop-mcp — Desktop Flight Recorder</title>
<style>
  body {{ font-family: system-ui, -apple-system, sans-serif; margin: 0; background: #0f172a; color: #e2e8f0; }}
  header {{ padding: 16px 24px; background: #1e293b; border-bottom: 1px solid #334155; display: flex; justify-content: space-between; align-items: center; }}
  h1 {{ font-size: 18px; margin: 0; }}
  .badge {{ background: #10b981; color: #052e16; padding: 4px 10px; border-radius: 999px; font-size: 12px; font-weight: 700; }}
  main {{ max-width: 1100px; margin: 24px auto; padding: 0 20px; }}
  table {{ width: 100%; border-collapse: collapse; background: #1e293b; border-radius: 10px; overflow: hidden; }}
  th, td {{ text-align: left; padding: 10px 14px; border-bottom: 1px solid #334155; font-size: 13px; }}
  th {{ background: #0b1220; color: #94a3b8; text-transform: uppercase; font-size: 11px; letter-spacing: 0.05em; }}
  .ok {{ color: #34d399; font-weight: 600; }}
  .err {{ color: #f87171; font-weight: 600; }}
  code {{ font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 12px; color: #93c5fd; }}
</style>
</head>
<body>
<header>
  <h1>noca-desktop-mcp — Flight Recorder Trace</h1>
  <span class="badge">{len(entries)} actions recorded</span>
</header>
<main>
  <table>
    <thead>
      <tr><th>#</th><th>Tool</th><th>Window</th><th>Status</th><th>State Transition</th><th>Hash</th></tr>
    </thead>
    <tbody id="rows"></tbody>
  </table>
</main>
<script>
const entries = {safe_json};
const tbody = document.getElementById("rows");
function cellText(parent, text, useCode, cls) {{
  const td = document.createElement("td");
  if (cls) td.className = cls;
  if (useCode) {{
    const code = document.createElement("code");
    code.textContent = text;
    td.appendChild(code);
  }} else {{
    td.textContent = text;
  }}
  parent.appendChild(td);
}}
for (const e of entries) {{
  const tr = document.createElement("tr");
  const st = String(e.status || "");
  const cls = st.toLowerCase().includes("ok") || st.toLowerCase().includes("exec") ? "ok" : "err";
  cellText(tr, String(e.seq ?? ""), false, "");
  cellText(tr, String(e.tool || ""), true, "");
  cellText(tr, String(e.target_window || "-"), false, "");
  cellText(tr, st, false, cls);
  cellText(tr, `${{e.before_state_id || "-"}} -> ${{e.after_state_id || "-"}}`, true, "");
  cellText(tr, String(e.entry_hash || "").slice(0, 12), true, "");
  tbody.appendChild(tr);
}}
</script>
</body>
</html>
"""
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(doc, encoding="utf-8")
    return out
