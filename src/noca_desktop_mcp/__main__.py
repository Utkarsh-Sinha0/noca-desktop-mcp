"""CLI entrypoint for noca-desktop-mcp (serve, doctor, attach, detach, init-config, profiles)."""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

from . import __version__
from .attach import attach_to_harness, detach_from_harness
from .config import PROFILES, ConfigManager
from .doctor import run_doctor
from .server import NocaMcpServer


def _approve_challenge(challenge_id: str, state_dir: str | None = None) -> int:
    """Out-of-band human approval: sign a pending challenge with the owner-only HMAC key."""
    import hashlib
    import hmac
    import time

    base = Path(state_dir) if state_dir else Path.home() / ".noca-mcp"
    pending_path = base / "pending_approvals.json"
    key_path = base / ".approval_hmac_key"
    if not pending_path.exists() or not key_path.exists():
        print(
            json.dumps(
                {"ok": False, "error": "NO_PENDING_APPROVALS", "state_dir": str(base)}
            )
        )
        return 2
    try:
        pending = json.loads(pending_path.read_text(encoding="utf-8"))
    except Exception as exc:
        print(
            json.dumps(
                {"ok": False, "error": "PENDING_PARSE_ERROR", "message": str(exc)}
            )
        )
        return 2
    ch = pending.get(challenge_id)
    if not isinstance(ch, dict):
        print(
            json.dumps(
                {
                    "ok": False,
                    "error": "UNKNOWN_CHALLENGE",
                    "challenge_id": challenge_id,
                }
            )
        )
        return 2
    if time.time() > float(ch.get("expires_at", 0)):
        print(
            json.dumps(
                {
                    "ok": False,
                    "error": "CHALLENGE_EXPIRED",
                    "challenge_id": challenge_id,
                }
            )
        )
        return 2
    key = key_path.read_bytes()
    payload = f"{ch['challenge_id']}|{ch['window_id']}|{ch['action']}|{ch['ref']}|{ch['target_label']}".encode(
        "utf-8"
    )
    sig = hmac.new(key, payload, hashlib.sha256).hexdigest()
    token = f"{challenge_id}.{sig}"
    print(
        json.dumps(
            {
                "ok": True,
                "challenge_id": challenge_id,
                "window_id": ch.get("window_id"),
                "action": ch.get("action"),
                "target_label": ch.get("target_label"),
                "reason": ch.get("reason"),
                "approval_token": token,
            },
            indent=2,
        )
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    if argv is None:
        argv = sys.argv[1:]
    if not argv:
        # Bare invocation (`noca-desktop-mcp` / `uvx noca-desktop-mcp`) starts the stdio MCP
        # server, as expected by MCP registry and directory-generated client configs.
        argv = ["serve"]
    parser = argparse.ArgumentParser(
        prog="noca-desktop-mcp",
        description="Lightweight, parallel-safe, secure MCP server for NVIDIA NOCA.",
    )
    parser.add_argument(
        "--version", action="version", version=f"%(prog)s {__version__}"
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_serve = sub.add_parser(
        "serve", help="Start the MCP server (stdio or streamable_http)"
    )
    p_serve.add_argument("--config", help="Path to noca-mcp.toml")
    p_serve.add_argument(
        "--profile", choices=sorted(PROFILES.keys()), help="Built-in tuning profile"
    )
    p_serve.add_argument(
        "--transport", choices=["stdio", "streamable_http"], help="Override transport"
    )
    p_serve.add_argument("--noca-url", help="Override NOCA Computer Controller URL")

    p_doc = sub.add_parser(
        "doctor", help="Run cross-OS diagnostics and NOCA controller health check"
    )
    p_doc.add_argument("--config", help="Path to noca-mcp.toml")
    p_doc.add_argument("--profile", choices=sorted(PROFILES.keys()))
    p_doc.add_argument("--noca-url", help="Override NOCA URL")

    p_attach = sub.add_parser(
        "attach", help="Auto-attach noca-desktop-mcp to any MCP harness config"
    )
    p_attach.add_argument(
        "--harness",
        choices=[
            "opencode",
            "claude",
            "claude-desktop",
            "claude-code",
            "cursor",
            "windsurf",
            "zed",
            "cline",
            "roo",
            "custom",
        ],
    )
    p_attach.add_argument(
        "--auto",
        action="store_true",
        help="Auto-detect and attach to all installed MCP harnesses",
    )
    p_attach.add_argument(
        "--profile", default="deepseek-vision", choices=sorted(PROFILES.keys())
    )
    p_attach.add_argument(
        "--path", help="Explicit config file path (required for custom)"
    )
    p_attach.add_argument("--name", default="noca-desktop", help="MCP server key name")
    p_attach.add_argument("--dry-run", action="store_true")

    p_detach = sub.add_parser(
        "detach", help="Remove noca-desktop-mcp from an MCP harness config"
    )
    p_detach.add_argument(
        "--harness",
        required=True,
        choices=[
            "opencode",
            "claude",
            "claude-desktop",
            "claude-code",
            "cursor",
            "windsurf",
            "zed",
            "cline",
            "roo",
            "custom",
        ],
    )
    p_detach.add_argument("--path", help="Explicit config file path")
    p_detach.add_argument("--name", default="noca-desktop")

    p_setup = sub.add_parser(
        "setup",
        help="One-command setup: init config, probe NOCA controllers, run doctor, and attach harnesses",
    )
    p_setup.add_argument(
        "--profile", default="deepseek-vision", choices=sorted(PROFILES.keys())
    )
    p_setup.add_argument("--dest", default="noca-mcp.toml")
    p_setup.add_argument("--harness", default="auto")
    p_setup.add_argument("--dry-run", action="store_true")

    p_init = sub.add_parser(
        "init-config", help="Copy noca-mcp.example.toml to ./noca-mcp.toml"
    )
    p_init.add_argument("--dest", default="noca-mcp.toml")

    p_appr = sub.add_parser(
        "approve",
        help="Out-of-band human approval: sign a pending high-risk action challenge",
    )
    p_appr.add_argument("challenge_id")
    p_appr.add_argument(
        "--state-dir", help="Approval state directory (default ~/.noca-mcp)"
    )

    p_studio = sub.add_parser(
        "studio",
        aliases=["ui"],
        help="Launch the local visual customizer web UI with live impact notifications",
    )
    p_studio.add_argument("--config", default="noca-mcp.toml")
    p_studio.add_argument("--host", default="127.0.0.1")
    p_studio.add_argument("--port", type=int, default=8787)
    p_studio.add_argument("--profile", choices=sorted(PROFILES.keys()))
    p_studio.add_argument("--no-browser", action="store_true")

    sub.add_parser("profiles", help="List available built-in profiles")

    args = parser.parse_args(argv)

    if args.command in {"studio", "ui"}:
        from .studio import run_studio

        return run_studio(
            config_path=args.config,
            host=args.host,
            port=args.port,
            profile=args.profile,
            open_browser=not args.no_browser,
        )

    if args.command == "approve":
        return _approve_challenge(args.challenge_id, args.state_dir)

    if args.command == "setup":
        from .setup_wizard import run_setup

        res = run_setup(
            profile=args.profile,
            config_dest=args.dest,
            harness=args.harness,
            dry_run=args.dry_run,
        )
        print(json.dumps(res, indent=2))
        return 0

    if args.command == "profiles":
        print(json.dumps(PROFILES, indent=2))
        return 0

    if args.command == "attach":
        if args.auto:
            from .attach import detect_installed_harnesses

            found = detect_installed_harnesses()
            attached = [
                attach_to_harness(
                    harness=h,
                    profile=args.profile,
                    server_name=args.name,
                    dry_run=args.dry_run,
                )
                for h in found
            ]
            print(
                json.dumps({"ok": True, "auto": True, "attached": attached}, indent=2)
            )
            return 0
        if not args.harness:
            parser.error("attach requires --harness or --auto")
        res = attach_to_harness(
            harness=args.harness,
            profile=args.profile,
            config_path=args.path,
            server_name=args.name,
            dry_run=args.dry_run,
        )
        print(json.dumps(res, indent=2))
        return 0

    if args.command == "detach":
        res = detach_from_harness(
            harness=args.harness, config_path=args.path, server_name=args.name
        )
        print(json.dumps(res, indent=2))
        return 0

    if args.command == "init-config":
        src = Path(__file__).resolve().parents[2] / "noca-mcp.example.toml"
        dest = Path(args.dest)
        if src.exists():
            shutil.copyfile(src, dest)
        else:
            dest.write_text(
                "# See noca-mcp.example.toml in the repository.\n", encoding="utf-8"
            )
        print(f"Created {dest}")
        return 0

    cli_overrides: dict = {}
    if getattr(args, "noca_url", None):
        cli_overrides.setdefault("backends", {})["noca_url"] = args.noca_url
    if getattr(args, "transport", None):
        cli_overrides.setdefault("backends", {})["transport"] = args.transport

    cfg_mgr = ConfigManager(
        config_path=getattr(args, "config", None),
        profile=getattr(args, "profile", None),
        cli_overrides=cli_overrides,
    )
    server = NocaMcpServer(cfg_mgr)

    if args.command == "doctor":
        report = run_doctor(cfg_mgr.current, server.backend)
        print(json.dumps(report, indent=2))
        return 0 if report["ok"] else 1

    if args.command == "serve":
        if cfg_mgr.current.backends.transport == "streamable_http":
            server.serve_http()
        else:
            server.serve_stdio()
        return 0

    return 0


if __name__ == "__main__":
    sys.exit(main())
