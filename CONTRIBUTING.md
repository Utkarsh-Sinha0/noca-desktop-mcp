# Contributing to `noca-desktop-mcp`

Contributions, bug reports, OS compatibility fixes, and benchmark reproductions are welcome.

## Development Setup

```bash
git clone https://github.com/Utkarsh-Sinha0/noca-desktop-mcp
cd noca-desktop-mcp
python -m venv .venv
# Windows: .venv\Scripts\activate  |  macOS/Linux: source .venv/bin/activate
pip install -e ".[dev]"
```

## Running Verification Gates

Before opening a pull request, run the unit/integration suite and offline performance baseline:

```bash
# Full test suite (51 tests)
python -m unittest discover -s tests -v

# Offline latency, heap, and concurrency baseline
python benchmarks/run_benchmarks.py
python benchmarks/head_to_head_suite.py
```

If you have a live local NVIDIA NOCA controller (`https://127.0.0.1:8000`), see [`LIVE_BENCHMARK_REPORT.md`](LIVE_BENCHMARK_REPORT.md) for running the live real-system verification battery.

## Guidelines

- **Zero required core dependencies:** Keep `src/noca_desktop_mcp/` pure Python 3.11+ standard library; optional vision/image dependencies belong under `[project.optional-dependencies]`.
- **No secrets or personal paths:** Never commit `noca-mcp.toml`, `opencode.json`, tokens, local user paths, or unredacted window/tab titles in test fixtures or benchmark JSON.
- **Keep schemas lean:** Any change to tool descriptions or parameters should preserve compact `tools/list` token overhead.
- **Security first:** Changes affecting execution, file I/O, or perception must maintain DLP redaction, denylist enforcement, out-of-band HMAC approvals, and SHA-256 audit chain verification.

## License

By contributing, you agree that your contributions will be licensed under the repository's Source-Available & Commercial Dual License — see [`LICENSE`](LICENSE) and [`NOTICE`](NOTICE).
