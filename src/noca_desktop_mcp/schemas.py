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
        "description": "List windows (omit window_id) or observe a window's compact semantic UI tree/delta diff (0 image tokens).",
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
                "force_full": {"type": "boolean"},
            },
        },
    },
    {
        "name": "desktop_act",
        "description": "Focusless semantic action (by box_id, ref, or fuzzy target_name) or micro-sequence. Set skip_post_snapshot=true for fast chained steps.",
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
                "approval_token": {"type": "string"},
                "skip_post_snapshot": {"type": "boolean"},
                "steps": {"type": "array", "items": {"type": "object"}},
            },
        },
    },
    {
        "name": "desktop_visual",
        "description": "Local OCR (mode='ocr', 0 image tokens) or cropped/quadrant SoM screenshot with password blur and dedup.",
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
        "description": "Pointer (click/double_click/drag) or Unicode-safe keyboard input when semantic actions are unavailable.",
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
        "description": "Workflows: scroll_until, wait_for_stable, handoff_wait (2FA), file_dialog_validate, record/replay, export_trace.",
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": False,
        },
        "inputSchema": {
            "type": "object",
            "required": ["op"],
            "properties": {
                "target": {"type": "string"},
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
                "pattern": {"type": "string"},
                "resume_pattern": {"type": "string"},
                "reason": {"type": "string"},
                "direction": {"type": "string", "enum": ["down", "up"]},
                "max_scrolls": {"type": "integer"},
                "settle_ms": {"type": "integer"},
                "timeout_ms": {"type": "integer"},
                "file_path": {"type": "string"},
                "dialog_mode": {"type": "string", "enum": ["open", "save"]},
                "recipe_name": {"type": "string"},
                "params": {"type": "object"},
                "output_path": {"type": "string"},
            },
        },
    },
    {
        "name": "desktop_control",
        "description": "Runtime config_get/config_patch, explicit_stop/resume/kill_switch, and multi-target fleet routing.",
        "annotations": {
            "readOnlyHint": False,
            "destructiveHint": False,
            "idempotentHint": True,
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
                "patch": {"type": "object"},
                "target_id": {"type": "string"},
                "noca_url": {"type": "string"},
                "token_env": {"type": "string"},
                "ca_cert": {"type": "string"},
            },
        },
    },
    {
        "name": "desktop_doctor",
        "description": "Cross-OS diagnostics (permissions, display server, NOCA health, active profile).",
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
        "description": "Optional NOCA Browser (:8001 CDP) bridge: navigate, snapshot, act, evaluate, tabs, console with DLP/audit.",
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
        "description": "Optional NOCA Terminal (:8002) bridge: shell run and file I/O with DLP, approval gating, WAL, and audit.",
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
