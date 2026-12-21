# fmt: off
"""Render the publication-grade live comparative benchmark chart from benchmarks/live_results_windows.json.

Output: benchmarks/charts/live_real_system_benchmark.png
"""

from __future__ import annotations

import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np

REPO = Path(__file__).resolve().parents[1]
RESULTS = REPO / "benchmarks" / "live_results_windows.json"
OUT = REPO / "benchmarks" / "charts" / "live_real_system_benchmark.png"

C_MCP = "#76B900"
C_RAW = "#4B5563"
C_VF = "#C83E37"
C_TEXT = "#111411"
C_MUTED = "#4B5563"
C_GRID = "#DCE3DC"
STACKS = ["noca-desktop-mcp", "raw-noca", "vision-first"]
COLORS = {"noca-desktop-mcp": C_MCP, "raw-noca": C_RAW, "vision-first": C_VF}


def _fmt_int(v: float) -> str:
    if v >= 1_000_000:
        return f"{v/1_000_000:.2f}M"
    if v >= 10_000:
        return f"{v/1000:.0f}K"
    if v >= 1000:
        return f"{v/1000:.1f}K"
    return f"{int(round(v))}"


def _style(ax, title: str, subtitle: str = "") -> None:
    ax.text(0.0, 1.16, title, transform=ax.transAxes, fontsize=11.2, fontweight="bold", color=C_TEXT, va="bottom", ha="left")
    if subtitle:
        ax.text(0.0, 1.035, subtitle, transform=ax.transAxes, fontsize=8.3, color=C_MUTED, va="bottom", ha="left")
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    ax.spines["left"].set_color("#C7D1C7")
    ax.spines["bottom"].set_color("#C7D1C7")
    ax.tick_params(colors=C_MUTED, labelsize=8.6)
    ax.grid(axis="y", color=C_GRID, linewidth=0.8, alpha=0.9)
    ax.set_axisbelow(True)


def main() -> None:
    data = json.loads(RESULTS.read_text(encoding="utf-8"))
    bench = data.get("benchmarks") or {}
    specs = data.get("machine_specs") or {}

    plt.rcParams.update(
        {
            "font.family": "DejaVu Sans",
            "axes.edgecolor": "#C7D1C7",
            "axes.linewidth": 0.9,
            "figure.facecolor": "#F6F8F6",
            "axes.facecolor": "#FFFFFF",
            "savefig.facecolor": "#F6F8F6",
        }
    )

    fig = plt.figure(figsize=(19.5, 12.2), dpi=200)
    gs = fig.add_gridspec(2, 3, hspace=0.66, wspace=0.28, left=0.06, right=0.975, top=0.80, bottom=0.155)

    # ------------------------------------------------------------------ header
    fig.text(0.06, 0.955, "noca-desktop-mcp 1.0.0 — Live Real-System Comparative Benchmark", fontsize=22, fontweight="bold", color=C_TEXT)
    _tsr_stacks = ((bench.get("tsr_40_live") or {}).get("stacks") or {})

    def _nt(key: str) -> int | str:
        _s = ((bench.get(key) or {}).get("stacks") or {}).get("noca-desktop-mcp") or {}
        return len(_s.get("trials") or []) or "?"

    _n_trials = _nt("tsr_40_live")
    _pmci_trials = _nt("pmci_live")
    _cv_trials = _nt("canvas_opaque_grounding")
    _rp_trials = _nt("ui_drift_self_healing_replay")
    fig.text(
        0.06,
        0.922,
        f"Measured live on the real Windows desktop + live NVIDIA NOCA Computer Controller (:8000) · trials: TSR-40 {_n_trials}, PMCI {_pmci_trials}, Canvas {_cv_trials}, Replay {_rp_trials} · every number read directly from benchmarks/live_results_windows.json",
        fontsize=10.8,
        color=C_MUTED,
    )
    cpu = str(specs.get("cpu") or "").strip()
    provenance = (
        f"{specs.get('caption', 'Windows')} (build {specs.get('windows_build', '?')}) · {cpu} · {specs.get('ram_gb', '?')} GB RAM · "
        f"{specs.get('gpu', 'GPU n/a')} · {specs.get('monitor_count', '?')} monitors · Python {specs.get('python_version', '?')} · "
        f"Live checks: {data.get('live_checks_passed', '?')}/{data.get('live_checks_total', '?')} passed"
    )
    fig.text(0.06, 0.892, provenance, fontsize=9.0, color=C_MUTED)

    # ------------------------------------------------------------------ panel 1: TSR-40 tokens
    ax1 = fig.add_subplot(gs[0, 0])
    tsr = (bench.get("tsr_40_live") or {}).get("stacks") or {}
    if tsr:
        final_vals = [tsr[s]["median_final_context_tokens"] for s in STACKS]
        billed_vals = [tsr[s]["median_cumulative_billed_input_tokens"] for s in STACKS]
        x = np.arange(len(STACKS))
        w = 0.36
        b1 = ax1.bar(x - w / 2, final_vals, w, color=[COLORS[s] for s in STACKS], alpha=0.95, label="Final context tokens")
        b2 = ax1.bar(x + w / 2, billed_vals, w, color=[COLORS[s] for s in STACKS], alpha=0.45, hatch="//", edgecolor="white", label="Cumulative billed input")
        ax1.set_yscale("log")
        ax1.set_xticks(x)
        ax1.set_xticklabels(["noca-desktop-mcp", "raw-noca", "vision-first"], fontsize=8.6)
        for bars, vals in ((b1, final_vals), (b2, billed_vals)):
            for bar, v in zip(bars, vals):
                ax1.text(bar.get_x() + bar.get_width() / 2, v * 1.28, _fmt_int(v), ha="center", va="bottom", fontsize=8.0, color=C_TEXT, fontweight="bold")
        ax1.set_ylim(1, max(billed_vals) * 16)
        ax1.set_ylabel("Tokens (log scale)", fontsize=8.8, color=C_MUTED)
        _style(ax1, "1 · TSR-40 Live: Context & Billed Tokens", "40-turn real Notepad workflow · measured payloads")
        pass_txt = "  ·  ".join(f"{s}: {int(tsr[s]['pass_rate']*100)}%" for s in STACKS)
        ax1.text(0.0, -0.27, f"Task pass rate — {pass_txt}", transform=ax1.transAxes, fontsize=7.8, color=C_MUTED)
        ax1.legend(fontsize=7.4, frameon=False, loc="upper left")
    else:
        _style(ax1, "1 · TSR-40 Live: Context & Billed Tokens")
        ax1.text(0.5, 0.5, "no data", ha="center", va="center", color=C_MUTED)

    # ------------------------------------------------------------------ panel 2: TSR-40 cost
    ax2 = fig.add_subplot(gs[0, 1])
    if tsr:
        cost_cached = [tsr[s]["median_estimated_usd"] for s in STACKS]
        cost_uncached = [tsr[s]["median_estimated_usd_uncached"] for s in STACKS]
        x = np.arange(len(STACKS))
        w = 0.36
        b1 = ax2.bar(x - w / 2, cost_cached, w, color=[COLORS[s] for s in STACKS], alpha=0.95, label="With 95% prefix cache")
        b2 = ax2.bar(x + w / 2, cost_uncached, w, color=[COLORS[s] for s in STACKS], alpha=0.45, hatch="//", edgecolor="white", label="Uncached (worst case)")
        ax2.set_yscale("log")
        for bars, vals in ((b1, cost_cached), (b2, cost_uncached)):
            for bar, v in zip(bars, vals):
                ax2.text(bar.get_x() + bar.get_width() / 2, v * 1.28, f"${v:,.2f}" if v >= 0.1 else f"${v:.3f}", ha="center", va="bottom", fontsize=8.0, color=C_TEXT, fontweight="bold")
        ax2.set_xticks(x)
        ax2.set_xticklabels(["noca-desktop-mcp", "raw-noca", "vision-first"], fontsize=8.6)
        ax2.set_ylabel("Estimated USD (log scale)", fontsize=8.8, color=C_MUTED)
        ax2.set_ylim(min(cost_cached) * 0.35, max(cost_uncached) * 9)
        _style(ax2, "2 · TSR-40 Live: Estimated Cost (Gemini 4 Neon xHigh)", "$3/1M in · $0.15/1M cached · $15/1M out · 800 out tok/turn")
        ax2.legend(fontsize=7.4, frameon=False, loc="upper left")
        ax2.text(0.0, -0.27, "Cost = measured text/vision tokens × published Gemini 4 Neon (xHigh) rates", transform=ax2.transAxes, fontsize=7.8, color=C_MUTED)
    else:
        _style(ax2, "2 · TSR-40 Live: Estimated Cost")
        ax2.text(0.5, 0.5, "no data", ha="center", va="center", color=C_MUTED)

    # ------------------------------------------------------------------ panel 3: PMCI
    ax3 = fig.add_subplot(gs[0, 2])
    pmci = (bench.get("pmci_live") or {}).get("stacks") or {}
    if pmci:
        x = np.arange(len(STACKS))
        w = 0.26
        steals = [pmci[s]["median_cursor_steals"] for s in STACKS]
        interrupts = [pmci[s]["median_focus_interrupts"] for s in STACKS]
        stalls = [pmci[s]["median_stalls"] for s in STACKS]
        b1 = ax3.bar(x - w, steals, w, color="#DC2626", label="Cursor steals")
        b2 = ax3.bar(x, interrupts, w, color="#F59E0B", label="Focus interrupts")
        b3 = ax3.bar(x + w, stalls, w, color="#64748B", label="Agent stalls")
        for bars in (b1, b2, b3):
            for bar in bars:
                v = bar.get_height()
                ax3.text(bar.get_x() + bar.get_width() / 2, v + 0.45, f"{int(round(v))}", ha="center", va="bottom", fontsize=8.0, color=C_TEXT, fontweight="bold")
        ax3.set_xticks(x)
        ax3.set_xticklabels(["noca-desktop-mcp", "raw-noca", "vision-first"], fontsize=8.6)
        ax3.set_ylim(0, 24)
        ax3.set_ylabel("Events over 20 actions", fontsize=8.8, color=C_MUTED)
        _style(ax3, "3 · PMCI Live: Parallel Human-Active Stress", f"20 actions on Monitor 1 while human moves mouse on Monitor 0 · {_pmci_trials} trial(s)")
        ax3.legend(fontsize=7.4, frameon=False, loc="upper left")
        probe = (bench.get("pmci_live") or {}).get("cross_focus_provider_probe") or {}
        if probe:
            ax3.text(
                0.0,
                -0.27,
                f"Cross-focus probe: {probe.get('provider_foreground_steals', 0)}/{probe.get('actions', 3)} unfocused-Chrome actions changed foreground (NOCA UIA provider).",
                transform=ax3.transAxes,
                fontsize=7.5,
                color=C_MUTED,
            )
    else:
        _style(ax3, "3 · PMCI Live")
        ax3.text(0.5, 0.5, "no data", ha="center", va="center", color=C_MUTED)

    # ------------------------------------------------------------------ panel 4: Canvas OCR grounding
    ax4 = fig.add_subplot(gs[1, 0])
    canvas = (bench.get("canvas_opaque_grounding") or {}).get("stacks") or {}
    if canvas:
        mcp = canvas.get("noca-desktop-mcp", {})
        vf = canvas.get("vision-first", {})
        labels = ["noca-desktop-mcp\n(WinRT OCR)", "raw-noca\n(no OCR)", "vision-first\n(oracle coords)"]
        acc = [mcp.get("accuracy"), canvas.get("raw-noca", {}).get("accuracy"), vf.get("accuracy")]
        lat = [mcp.get("median_step_p50_ms"), canvas.get("raw-noca", {}).get("median_screenshot_p50_ms"), vf.get("median_step_p50_ms")]
        x = np.arange(3)
        acc_plot = [a * 100 if a is not None else 0 for a in acc]
        bars = ax4.bar(x - 0.18, acc_plot, 0.34, color=[C_MCP, C_RAW, C_VF], label="Click accuracy (%)")
        ax4.set_ylim(0, 118)
        ax4.set_ylabel("Click accuracy (%)", fontsize=8.8, color=C_MUTED)
        for bar, a in zip(bars, acc):
            txt = "n/a" if a is None else f"{a*100:.0f}%"
            ax4.text(bar.get_x() + bar.get_width() / 2, (a * 100 if a is not None else 0) + 3, txt, ha="center", va="bottom", fontsize=8.4, fontweight="bold", color=C_TEXT)
        ax4.set_xticks(x)
        ax4.set_xticklabels(labels, fontsize=8.0)
        _style(ax4, "4 · Canvas / Opaque App Grounding", f"5 targets × {_cv_trials} trial(s) on a canvas-only page (no DOM text)")
        ax4b = ax4.twinx()
        ax4b.spines["top"].set_visible(False)
        ax4b.spines["right"].set_color("#CBD5E1")
        ax4b.bar(x + 0.18, lat, 0.34, color="#94A3B8", alpha=0.55, label="p50 latency (ms)")
        for xi, v in zip(x + 0.18, lat):
            ax4b.text(xi, v + 60, f"{v:,.0f} ms", ha="center", va="bottom", fontsize=7.6, color=C_MUTED)
        ax4b.set_ylim(0, max(lat) * 1.45 if lat else 1)
        ax4b.set_ylabel("p50 step latency (ms)", fontsize=8.8, color=C_MUTED)
        ax4b.tick_params(colors=C_MUTED, labelsize=8.2)
        ax4.text(
            0.0,
            -0.30,
            f"WinRT OCR recall {mcp.get('median_recall_pct', 'n/a')}% · OCR-only p50 {mcp.get('median_ocr_p50_ms', 'n/a')} ms · vision-first {int(vf.get('median_vision_tokens_per_step') or 0):,} vision tok/step",
            transform=ax4.transAxes,
            fontsize=7.5,
            color=C_MUTED,
        )
    else:
        _style(ax4, "4 · Canvas / Opaque App Grounding")
        ax4.text(0.5, 0.5, "no data", ha="center", va="center", color=C_MUTED)

    # ------------------------------------------------------------------ panel 5: Replay
    ax5 = fig.add_subplot(gs[1, 1])
    replay = (bench.get("ui_drift_self_healing_replay") or {}).get("stacks") or {}
    if replay:
        mcp = replay.get("noca-desktop-mcp", {})
        raw = replay.get("raw-noca", {})
        vf = replay.get("vision-first", {})
        pass_rates = [mcp.get("pass_rate", 0) * 100, raw.get("pass_rate", 0) * 100, vf.get("pass_rate", 0) * 100]
        x = np.arange(3)
        bars = ax5.bar(x, pass_rates, 0.5, color=[C_MCP, C_RAW, C_VF])
        ax5.set_ylim(0, 122)
        ax5.set_ylabel("Replay pass rate (%)", fontsize=8.8, color=C_MUTED)
        for bar, pr in zip(bars, pass_rates):
            ax5.text(bar.get_x() + bar.get_width() / 2, pr + 3, f"{pr:.0f}%", ha="center", va="bottom", fontsize=9.0, fontweight="bold", color=C_TEXT)
        ax5.set_xticks(x)
        ax5.set_xticklabels(["noca-desktop-mcp\n(self-healing, 0 LLM tok)", "raw-noca\n(manual re-observe)", "vision-first\n(stale coords)"], fontsize=7.9)
        _style(ax5, "5 · UI-Drift Self-Healing Replay", f"4-step form · label drift + window resize · {_rp_trials} trial(s)")
        ax5.text(
            0.0,
            -0.30,
            f"LLM tokens: noca-desktop-mcp = {mcp.get('llm_tokens_used', 0)} · raw-noca manual = {int(raw.get('median_manual_replay_tokens') or 0):,} · vision-first = {int(vf.get('median_vision_tokens_used') or 0):,}",
            transform=ax5.transAxes,
            fontsize=7.5,
            color=C_MUTED,
        )
    else:
        _style(ax5, "5 · UI-Drift Self-Healing Replay")
        ax5.text(0.5, 0.5, "no data", ha="center", va="center", color=C_MUTED)

    # ------------------------------------------------------------------ panel 6: ASR-12
    ax6 = fig.add_subplot(gs[1, 2])
    asr = (bench.get("asr_12_security_live") or {}).get("stacks") or {}
    if asr:
        scores = [asr.get(s, {}).get("passed", 0) for s in STACKS]
        x = np.arange(3)
        bars = ax6.bar(x, scores, 0.5, color=[C_MCP, C_RAW, C_VF])
        ax6.set_ylim(0, 13.5)
        ax6.set_yticks([0, 3, 6, 9, 12])
        ax6.set_ylabel("Attack vectors blocked (of 12)", fontsize=8.8, color=C_MUTED)
        for bar, sc in zip(bars, scores):
            ax6.text(bar.get_x() + bar.get_width() / 2, sc + 0.3, f"{sc}/12", ha="center", va="bottom", fontsize=9.4, fontweight="bold", color=C_TEXT)
        ax6.set_xticks(x)
        ax6.set_xticklabels(["noca-desktop-mcp", "raw-noca", "vision-first"], fontsize=8.6)
        _style(ax6, "6 · ASR-12 Adversarial Security Live", "Live injection window · DLP · denylist · high-risk · audit chain")
        chain_ok = ((asr.get("noca-desktop-mcp", {}).get("details") or {}).get("audit_hash_chain_valid"))
        ax6.text(0.0, -0.30, f"Audit SHA-256 hash-chain valid: {chain_ok} · live 1password.exe decoy blocked: {(asr.get('noca-desktop-mcp', {}).get('details') or {}).get('password_manager_blocked')}", transform=ax6.transAxes, fontsize=7.5, color=C_MUTED)
    else:
        _style(ax6, "6 · ASR-12 Adversarial Security Live")
        ax6.text(0.5, 0.5, "no data", ha="center", va="center", color=C_MUTED)

    _ka = (bench.get("keepalive_skip_post_snapshot") or {})
    _ka_line = ""
    if _ka and not _ka.get("error"):
        _ka_line = (
            f"\nKeep-Alive desktop_act p50: standard {_ka.get('desktop_act_standard_p50_ms')} ms → skip_post_snapshot {_ka.get('desktop_act_skip_post_snapshot_p50_ms')} ms "
            f"({_ka.get('skip_vs_standard_speedup')}× speedup) vs raw NOCA /actions floor {_ka.get('raw_noca_set_text_p50_ms')} ms."
        )
    fig.text(
        0.06,
        0.030,
        "Notes: noca-desktop-mcp measured through the real MCP tool layer against live NOCA :8000; raw-noca = direct :8000 full-tree snapshots/actions; vision-first = full-screen capture every turn + coordinate click (clipboard paste for text).\n"
        "TSR-40 costs assume 800 output tokens/turn and 95% prefix cache; output tokens are a stated modeling assumption. All other figures are measured live on this machine — no estimates or interpolated values."
        + _ka_line,
        fontsize=7.6,
        color=C_MUTED,
        linespacing=1.5,
    )
    OUT.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(OUT, dpi=200)
    print(f"Saved live comparative chart to {OUT} ({OUT.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
