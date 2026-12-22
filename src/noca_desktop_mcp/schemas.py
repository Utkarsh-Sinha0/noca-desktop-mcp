"""Declarative MCP tool and resource schema definitions for noca-desktop-mcp.

Pre-built once at import time so `tools/list` and `resources/list` incur zero
per-call schema reconstruction overhead.
"""

from __future__ import annotations

from typing import Any

CAPABILITY_TOOL_GROUPS: dict[str, set[str]] = {
    "desktop": {
        "desktop_state",
        "desktop_act",
        "desktop_visual",
        "desktop_input",
        "desktop_workflow",
    },
    "browser": {"browser_bridge"},
    "terminal": {"terminal_exec"},
}

TOOL_TO_CAPABILITY: dict[str, str] = {
    tool: cap for cap, tools in CAPABILITY_TOOL_GROUPS.items() for tool in tools
}


def filter_tools_for_capabilities(capabilities: Any) -> list[dict[str, Any]]:
    """Return only MCP tool schemas whose owning capability is enabled."""
    desktop_on = bool(getattr(capabilities, "desktop_enabled", True))
    browser_on = bool(getattr(capabilities, "browser_enabled", True))
    terminal_on = bool(getattr(capabilities, "terminal_enabled", True))
    enabled = {
        "desktop": desktop_on,
        "browser": browser_on,
        "terminal": terminal_on,
    }
    return [
        t
        for t in TOOL_DEFINITIONS
        if enabled.get(TOOL_TO_CAPABILITY.get(t["name"], ""), True)
    ]


TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": "desktop_state",
        "description": (
            "Primary observer: list windows (omit window_id) or read a window's compact "
            "semantic UIA tree/delta diff (0 image tokens). Use before desktop_visual."
        ),
        "annotations": {
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
        },
        "inputSchema": {
            "type": "object",
            "properties": {
                "target": {"type": "string", "description": "Target host ID"},
                "window_id": {"type": "string", "description": "Window ID; omit to list windows"},
                "force_full": {"type": "boolean", "description": "Return full tree instead of delta"},
            },
        },
    },
    {
        "name": "desktop_act",
        "description": (
            "Primary focusless UIA action (by box_id, ref, or fuzzy target_name) or batched steps. "
            "Prefer over desktop_input; set skip_post_snapshot=true for fast chained steps."
        ),
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": False,
        },
        "inputSchema": {
            "type": "object",
            "required": ["window_id"],
            "properties": {
                "target": {"type": "string"},
                "window_id": {"type": "string"},
                "box_id": {"type": "integer"},
                "ref": {"type": "string"},
                "target_name": {"type": "string"},
                "target_role": {"type": "string"},
                "action": {
                    "type": "string",
                    "enum": ["press", "set_text", "select", "expand", "collapse", "focus"],
                },
                "text": {"type": "string"},
                "confirm_high_risk": {"type": "boolean"},
                "approval_token": {"type": "string", "description": "Out-of-band HMAC token"},
                "skip_post_snapshot": {"type": "boolean", "description": "Skip post-action UIA read"},
                "steps": {"type": "array", "items": {"type": "object"}},
            },
        },
    },
    {
        "name": "desktop_visual",
        "description": (
            "Fallback observer when UIA lacks nodes: local WinRT OCR (mode='ocr', 0 image tok) "
            "or cropped/quadrant SoM screenshot with password blur and frame dedup."
        ),
        "annotations": {
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
        },
        "inputSchema": {
            "type": "object",
            "properties": {
                "target": {"type": "string"},
                "window_id": {"type": "string"},
                "mode": {"type": "string", "enum": ["screenshot", "ocr"]},
                "quadrant": {"type": "string", "enum": ["tl", "tr", "bl", "br", "center"]},
                "crop": {
                    "type": "array",
                    "items": {"type": "integer"},
                    "minItems": 4,
                    "maxItems": 4,
                },
                "force": {"type": "boolean"},
            },
        },
    },
    {
        "name": "desktop_input",
        "description": (
            "Fallback hardware pointer (click/double_click/drag) or Unicode-safe keyboard input "
            "only when desktop_act semantic UIA actions are unavailable."
        ),
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": True,
            "idempotentHint": False,
        },
        "inputSchema": {
            "type": "object",
            "required": ["window_id", "kind"],
            "properties": {
                "target": {"type": "string"},
                "window_id": {"type": "string"},
                "kind": {
                    "type": "string",
                    "enum": ["click", "double_click", "drag", "type", "keys"],
                },
                "box_id": {"type": "integer"},
                "x": {"type": "integer"},
                "y": {"type": "integer"},
                "to_x": {"type": "integer"},
                "to_y": {"type": "integer"},
                "text": {"type": "string"},
                "keys": {"type": "string"},
                "confirm_high_risk": {"type": "boolean"},
            },
        },
    },
    {
        "name": "desktop_workflow",
        "description": (
            "Composite desktop workflows. Pass op + its fields: "
            "scroll_until(window_id,pattern,direction,max_scrolls), "
            "wait_for_stable(window_id,settle_ms,timeout_ms), "
            "handoff_wait(reason,resume_pattern), "
            "file_dialog_validate(file_path,dialog_mode), "
            "record_start/stop/replay(recipe_name,params), "
            "export_trace(output_path)."
        ),
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": False,
        },
        "inputSchema": {
            "type": "object",
            "required": ["op"],
            "properties": {
                "target": {"type": "string", "description": "Target host ID"},
                "op": {
                    "type": "string",
                    "enum": [
                        "scroll_until",
                        "wait_for_stable",
                        "handoff_wait",
                        "file_dialog_validate",
                        "record_start",
                        "record_stop",
                        "replay",
                        "export_trace",
                    ],
                },
                "window_id": {"type": "string"},
                "pattern": {"type": "string", "description": "Regex/text for scroll_until"},
                "resume_pattern": {"type": "string", "description": "Regex to end handoff_wait"},
                "reason": {"type": "string"},
                "direction": {"type": "string", "enum": ["down", "up"]},
                "max_scrolls": {"type": "integer"},
                "settle_ms": {"type": "integer"},
                "timeout_ms": {"type": "integer"},
                "file_path": {"type": "string"},
                "dialog_mode": {"type": "string", "enum": ["open", "save"]},
                "recipe_name": {"type": "string"},
                "params": {"type": "object", "description": "Variables for replay"},
                "output_path": {"type": "string"},
            },
        },
    },
    {
        "name": "desktop_control",
        "description": (
            "Server lifecycle, config & fleet routing (not UI actions). "
            "Ops: status/explicit_stop/resume/trip_kill_switch, "
            "config_get/config_patch(patch), "
            "target_register(target_id,noca_url,token_env,ca_cert)/target_list."
        ),
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": False,
        },
        "inputSchema": {
            "type": "object",
            "required": ["op"],
            "properties": {
                "op": {
                    "type": "string",
                    "enum": [
                        "status",
                        "explicit_stop",
                        "resume",
                        "trip_kill_switch",
                        "config_get",
                        "config_patch",
                        "target_register",
                        "target_list",
                    ],
                },
                "patch": {"type": "object", "description": "JSON patch for config_patch"},
                "target_id": {"type": "string"},
                "noca_url": {"type": "string"},
                "token_env": {"type": "string"},
                "ca_cert": {"type": "string"},
            },
        },
    },
    {
        "name": "desktop_doctor",
        "description": (
            "Read-only cross-OS health check: returns NOCA connectivity, OS permissions, "
            "display server, OCR backend, and active profile."
        ),
        "annotations": {
            "readOnlyHint": True,
            "destructiveHint": False,
            "idempotentHint": True,
        },
        "inputSchema": {
            "type": "object",
            "properties": {"target": {"type": "string"}},
        },
    },
    {
        "name": "browser_bridge",
        "description": (
            "Optional NOCA Browser (:8001 CDP) for focusless web automation with DLP/audit: "
            "navigate(url), snapshot(include_shadow_dom,max_nodes), act(action,selector/ref,text), "
            "evaluate(expression), tabs, console."
        ),
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": False,
        },
        "inputSchema": {
            "type": "object",
            "required": ["op"],
            "properties": {
                "op": {
                    "type": "string",
                    "enum": ["health", "navigate", "snapshot", "act", "evaluate", "tabs", "console"],
                },
                "url": {"type": "string"},
                "action": {"type": "string"},
                "selector": {"type": "string"},
                "ref": {"type": "string"},
                "text": {"type": "string"},
                "expression": {"type": "string"},
                "include_shadow_dom": {"type": "boolean"},
                "max_nodes": {"type": "integer"},
            },
        },
    },
    {
        "name": "terminal_exec",
        "description": (
            "Optional NOCA Terminal (:8002) with DLP, HMAC approval & WAL: "
            "run(command,cwd,timeout_ms), read_file/list_dir(path), write_file(path,content)."
        ),
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": True,
            "idempotentHint": False,
        },
        "inputSchema": {
            "type": "object",
            "required": ["op"],
            "properties": {
                "op": {
                    "type": "string",
                    "enum": ["health", "run", "read_file", "write_file", "list_dir"],
                },
                "command": {"type": "string"},
                "cwd": {"type": "string"},
                "path": {"type": "string"},
                "content": {"type": "string"},
                "timeout_ms": {"type": "integer"},
                "confirm_high_risk": {"type": "boolean"},
                "approval_token": {"type": "string"},
            },
        },
    },
]

RESOURCE_DEFINITIONS: list[dict[str, Any]] = [
    {
        "uri": "desktop://windows",
        "name": "Visible Desktop Windows",
        "mimeType": "application/json",
    },
    {
        "uri": "desktop://audit/recent",
        "name": "Tamper-Evident Action Audit Log",
        "mimeType": "application/json",
    },
    {
        "uri": "desktop://config",
        "name": "Active Runtime Configuration",
        "mimeType": "application/json",
    },
    {
        "uri": "desktop://targets",
        "name": "Registered Target Machines",
        "mimeType": "application/json",
    },
]
