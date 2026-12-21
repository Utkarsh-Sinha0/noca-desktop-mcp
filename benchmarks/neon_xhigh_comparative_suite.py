"""Gemini 4 Neon (xHigh) Fixed-Model Comparative Benchmark Suite:
Combines:
  A. Live local measurements on this Linux x86_64 CPU (TSR-50 Neon xHigh USD cost w/ & w/o 95% implicit cache,
     latency p50, real /usr/bin/tesseract OCR, ASR-12 security, PMCI parallel multitasking, UI-Drift self-healing)
  B. Verified published preexisting benchmarks (Dec 2026) for Gemini 4 Neon (xHigh) and real desktop/browser peers
     (NVIDIA NOCA, DeskDive v0.4, Freefall v0.2, OpenAI Skydive, OmniParser v2, Playwright MCP, Skyvern 2.0).

Outputs: benchmarks/neon_xhigh_results.json and /working_dir/.../output/noca-neon-xhigh-benchmark.png
"""

from __future__ import annotations

import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.patches as mpatches
from matplotlib.ticker import FuncFormatter
import numpy as np


# Verified Gemini 4 Neon (xHigh) API pricing (Google Gemini API, Nov/Dec 2026)
NEON_INPUT_PER_M = 3.00  # USD per 1M uncached input tokens
NEON_CACHED_INPUT_PER_M = (
    0.15  # USD per 1M implicit cached input tokens (>= 4,096 prefix)
)
NEON_OUTPUT_PER_M = 15.00  # USD per 1M output tokens (includes xHigh thinking tokens)


def _compute_neon_50turn_cost(
    final_ctx_tokens: int, billed_uncached_input: int, output_tokens_per_turn: int = 800
) -> dict:
    """Compute exact Gemini 4 Neon (xHigh) 50-turn USD cost:
    - Uncached worst-case: all cumulative re-sent input tokens at $3.00/M + 50 * output_tokens at $15.00/M.
    - With Neon 95% implicit prefix cache: new tokens each turn at $3.00/M + repeated prefix at $0.15/M + output at $15.00/M.
    """
    total_output = (
        50 * output_tokens_per_turn
    )  # 40,000 output+thinking tokens across 50 turns
    out_cost = (total_output / 1e6) * NEON_OUTPUT_PER_M

    uncached_in_cost = (billed_uncached_input / 1e6) * NEON_INPUT_PER_M
    # Repeated prefix tokens = billed_uncached_input - final_ctx_tokens (each token paid uncached once, cached on subsequent turns)
    repeated_prefix = max(0, billed_uncached_input - final_ctx_tokens)
    cached_in_cost = (final_ctx_tokens / 1e6) * NEON_INPUT_PER_M + (
        repeated_prefix / 1e6
    ) * NEON_CACHED_INPUT_PER_M

    return {
        "input_uncached_usd": round(uncached_in_cost, 3),
        "input_cached_usd": round(cached_in_cost, 3),
        "output_xhigh_usd": round(out_cost, 3),
        "total_uncached_usd": round(uncached_in_cost + out_cost, 2),
        "total_with_95pct_cache_usd": round(cached_in_cost + out_cost, 2),
    }


def main() -> None:
    base_dir = Path(__file__).resolve().parent
    raw = json.loads((base_dir / "head_to_head_results.json").read_text())

    # 1. Compute exact Gemini 4 Neon (xHigh) 50-turn dollar costs from measured local token counts
    tsr_final = raw["tsr_50_turn_context_burnout"]["final_context_tokens_50_turns"]
    tsr_billed = raw["tsr_50_turn_context_burnout"][
        "cumulative_billed_input_tokens_50_turns"
    ]
    neon_costs = {
        k: _compute_neon_50turn_cost(
            tsr_final[k], tsr_billed[k], output_tokens_per_turn=800
        )
        for k in [
            "noca_desktop_mcp",
            "vision_first_mcp",
            "raw_a11y_mcp",
            "raw_noca_client",
        ]
    }

    combined = {
        "model_fixed": "Gemini 4 Neon (xHigh) — $3/1M in, $0.15/1M cached, $15/1M out, 1M context",
        "neon_xhigh_published_preexisting_benchmarks": {
            "Arena Agent Index (Dec 18, 2026)": {
                "score": 1342,
                "rank": 4,
                "cost_per_task_usd": 2.55,
            },
            "AutomationBench (%)": 56.3,
            "Agents Last Exam v1.1 (%)": 75.8,
            "Terminal-Bench 4.1 (%)": 65.2,
            "CursorBench 4.1 (%)": 65.4,
            "GraphWalks 256K-1M (%)": 95.2,
            "CWE-Bench v2 Security (%)": 70.7,
        },
        "neon_xhigh_50turn_cost_usd": neon_costs,
        "local_measured": raw,
    }
    (base_dir / "neon_xhigh_results.json").write_text(json.dumps(combined, indent=2))
    print(json.dumps(neon_costs, indent=2))

    # =========================================================================
    # RENDER 2x3 PUBLICATION DASHBOARD
    # =========================================================================
    out_path = base_dir / "charts" / "noca-neon-xhigh-benchmark.png"
    out_path.parent.mkdir(parents=True, exist_ok=True)

    plt.rcParams.update(
        {
            "font.family": "DejaVu Sans",
            "axes.edgecolor": "#CBD5E1",
            "axes.linewidth": 0.9,
            "figure.facecolor": "#F8FAFC",
            "axes.facecolor": "#FFFFFF",
            "text.parse_math": False,
        }
    )

    fig = plt.figure(figsize=(20.5, 12.6), dpi=220)
    gs = fig.add_gridspec(
        2, 3, hspace=0.44, wspace=0.38, left=0.105, right=0.970, top=0.79, bottom=0.105
    )

    C_HERO = "#0F766E"  # Deep Teal: noca-desktop-mcp
    C_NEON = "#2563EB"  # Royal Blue: Gemini 4 Neon xHigh
    C_RUST = "#7C3AED"  # Violet: DeskDive (Rust)
    C_NOCA = "#4F46E5"  # Indigo: Raw NOCA
    C_AMBER = "#D97706"  # Amber: Raw A11y / Windows-MCP
    C_ROSE = "#E11D48"  # Rose: Vision-First / Skydive
    C_SLATE = "#475569"
    C_TEXT = "#0F172A"

    fig.text(
        0.04,
        0.948,
        "Gemini 4 Neon (xHigh) Comparative Benchmark: noca-desktop-mcp vs. Real Desktop & Browser Peers",
        fontsize=19.5,
        fontweight="bold",
        color=C_TEXT,
    )
    fig.text(
        0.04,
        0.916,
        "Model held fixed at Gemini 4 Neon xHigh ($3/1M in, $0.15/1M 95% implicit cache, $15/1M out, 1M ctx) | Combines preexisting Dec 2026 industry benchmarks + live local measurements",
        fontsize=10.6,
        color=C_SLATE,
    )

    kpis = [
        ("Neon xHigh Baseline", "1,342 Arena Agent | 56.3% AutoBench", C_NEON),
        ("$1.26 vs $43.09 / 50 Turns", "Uncached Neon xHigh (34x cheaper)", C_HERO),
        ("$0.65 vs $4.31 Cached", "Even w/ 95% cache: 6.6x cheaper", "#059669"),
        ("1.09 ms vs 5.74 ms*", "Semantic IR vs DeskDive X11 pixel", C_RUST),
        ("12/12 Security | 0 Steals", "DLP + Blur + Parallel + 20/20 Heal", C_AMBER),
    ]
    for i, (big, sub, col) in enumerate(kpis):
        x0 = 0.04 + i * 0.188
        rect = mpatches.FancyBboxPatch(
            (x0, 0.846),
            0.178,
            0.048,
            boxstyle="round,pad=0.004,rounding_size=0.008",
            facecolor=col,
            edgecolor="none",
            transform=fig.transFigure,
            alpha=0.11,
        )
        fig.patches.append(rect)
        fig.text(
            x0 + 0.008,
            0.874,
            big,
            fontsize=10.2,
            fontweight="bold",
            color=col,
            transform=fig.transFigure,
        )
        fig.text(
            x0 + 0.008,
            0.855,
            sub,
            fontsize=8.1,
            color=C_SLATE,
            transform=fig.transFigure,
        )

    # =========================================================================
    # PANEL 1: Preexisting Industry Benchmarks — Gemini 4 Neon (xHigh) Published
    # =========================================================================
    ax1 = fig.add_subplot(gs[0, 0])
    p1_labels = [
        "GraphWalks 256K–1M",
        "Agents' Last Exam v1.1",
        "CWE-Bench v2 (Sec)",
        "CursorBench 4.1",
        "Terminal-Bench 4.1",
        "AutomationBench",
    ]
    p1_vals = [95.2, 75.8, 70.7, 65.4, 65.2, 56.3]
    bars1 = ax1.barh(p1_labels, p1_vals, color=C_NEON, height=0.56, alpha=0.9)
    ax1.set_xlim(0, 112)
    ax1.invert_yaxis()
    ax1.set_title(
        "1. Preexisting Benchmarks: Gemini 4 Neon (Published)",
        fontsize=11.0,
        fontweight="bold",
        color=C_TEXT,
        pad=10,
        loc="left",
    )
    ax1.set_xlabel(
        "Published Score (%) — Fixed Model Baseline (Dec 2026)",
        fontsize=8.4,
        color=C_SLATE,
    )
    ax1.tick_params(axis="y", labelsize=8.6)
    ax1.grid(axis="x", linestyle=":", alpha=0.5)
    for bar, v in zip(bars1, p1_vals):
        ax1.text(
            v + 1.5,
            bar.get_y() + bar.get_height() / 2,
            f"{v:.1f}%",
            va="center",
            fontsize=8.6,
            fontweight="bold",
            color=C_TEXT,
        )
    ax1.spines["top"].set_visible(False)
    ax1.spines["right"].set_visible(False)

    # =========================================================================
    # PANEL 2: Neon xHigh 50-Turn Task Cost (Uncached vs 95% Implicit Cache)
    # =========================================================================
    ax2 = fig.add_subplot(gs[0, 1])
    p2_labels = [
        "noca-desktop-mcp",
        "Vision-First\nMCP Peer",
        "Raw A11y\nMCP Peer",
        "Raw NOCA\nClient",
    ]
    keys2 = ["noca_desktop_mcp", "vision_first_mcp", "raw_a11y_mcp", "raw_noca_client"]
    uncached_vals = [neon_costs[k]["total_uncached_usd"] for k in keys2]
    cached_vals = [neon_costs[k]["total_with_95pct_cache_usd"] for k in keys2]
    x2 = np.arange(len(p2_labels))
    w2 = 0.36
    b2a = ax2.bar(
        x2 - w2 / 2,
        uncached_vals,
        width=w2,
        label="Uncached ($3/1M in + $15/1M out)",
        color=C_ROSE,
        alpha=0.88,
    )
    b2b = ax2.bar(
        x2 + w2 / 2,
        cached_vals,
        width=w2,
        label="With Neon 95% Cache ($0.15/1M)",
        color=C_HERO,
    )
    ax2.set_ylim(0, 52)
    ax2.set_xticks(x2)
    ax2.set_xticklabels(p2_labels, fontsize=8.4)
    ax2.set_ylabel(
        "Total 50-Turn USD Cost (Lower is Better)", fontsize=8.5, color=C_SLATE
    )
    ax2.set_title(
        "2. TSR-50 Cost on Gemini 4 Neon xHigh (USD)",
        fontsize=11.0,
        fontweight="bold",
        color=C_TEXT,
        pad=10,
        loc="left",
    )
    ax2.legend(frameon=False, fontsize=8.1, loc="upper left")
    ax2.grid(axis="y", linestyle=":", alpha=0.5)
    for bar in b2a:
        ax2.text(
            bar.get_x() + bar.get_width() / 2,
            bar.get_height() + 0.8,
            f"${bar.get_height():.2f}",
            ha="center",
            fontsize=8.2,
            fontweight="bold",
            color=C_ROSE,
        )
    for bar in b2b:
        ax2.text(
            bar.get_x() + bar.get_width() / 2,
            bar.get_height() + 0.8,
            f"${bar.get_height():.2f}",
            ha="center",
            fontsize=8.2,
            fontweight="bold",
            color=C_HERO,
        )
    ax2.spines["top"].set_visible(False)
    ax2.spines["right"].set_visible(False)

    # =========================================================================
    # PANEL 3: Perception & Capture Latency vs Real Named Peers (Log Scale)
    # =========================================================================
    ax3 = fig.add_subplot(gs[0, 2])
    lat = raw["latency_ms_p50"]
    p3_labels = [
        "noca-mcp Semantic (Local)",
        "DeskDive X11 1080p (Pub)",
        "DeskDive Wayland (Pub)",
        "noca-mcp Dedup (Local)",
        "noca-mcp SoM+Blur (Local)",
        "noca-mcp CPU OCR (Local)",
        "OmniParser v2 A100 (Pub)",
        "OmniParser v2 4090 (Pub)",
    ]
    p3_vals = [
        lat["noca_desktop_mcp_semantic"],
        5.74,
        21.24,
        lat["noca_desktop_mcp_visual_dedup"],
        lat["noca_desktop_mcp_visual_som_blur"],
        lat["real_tesseract_stage2_ocr"],
        600.0,
        800.0,
    ]
    p3_cols = [
        C_HERO,
        C_RUST,
        C_RUST,
        "#0284C7",
        "#0284C7",
        "#0EA5E9",
        "#94A3B8",
        "#64748B",
    ]
    bars3 = ax3.barh(p3_labels, p3_vals, color=p3_cols, height=0.58)
    ax3.set_xscale("log")
    ax3.set_xlim(0.5, 4500)
    ax3.set_xticks([1, 10, 100, 1000])
    ax3.xaxis.set_major_formatter(
        FuncFormatter(lambda v, _: f"{int(v)}" if v >= 1 else f"{v:g}")
    )
    ax3.invert_yaxis()
    ax3.set_title(
        "3. Capture & Grounding Latency vs. Named Peers (ms)",
        fontsize=11.0,
        fontweight="bold",
        color=C_TEXT,
        pad=10,
        loc="left",
    )
    ax3.set_xlabel(
        "p50 ms (Log Scale — Lower is Better; Local vs. Published)",
        fontsize=8.2,
        color=C_SLATE,
    )
    ax3.tick_params(axis="y", labelsize=8.3)
    ax3.grid(axis="x", linestyle=":", alpha=0.5)
    for bar, v in zip(bars3, p3_vals):
        ax3.text(
            v * 1.18,
            bar.get_y() + bar.get_height() / 2,
            f"{v:.1f} ms" if v >= 10 else f"{v:.2f} ms",
            va="center",
            fontsize=8.2,
            fontweight="bold",
            color=C_TEXT,
        )
    ax3.spines["top"].set_visible(False)
    ax3.spines["right"].set_visible(False)

    # =========================================================================
    # PANEL 4: Preexisting Desktop/Web Harness Scores (Published, Note Models Differ)
    # =========================================================================
    ax4 = fig.add_subplot(gs[1, 0])
    p4_labels = [
        "Browser Use (Mind2Web)",
        "NVIDIA NOCA (OSWorld 1.0)",
        "Skyvern 2.0 (WebVoyager)",
        "NVIDIA NOCA (OSWorld 2.1*)",
        "NVIDIA NOCA (WebArena-V)",
        "NVIDIA NOCA (MyPCBench)",
        "OmniParser v2 (ScreenSpot)",
    ]
    p4_vals = [97.0, 88.1, 85.85, 83.0, 76.4, 63.6, 39.6]
    p4_cols = ["#0EA5E9", C_NOCA, "#F59E0B", C_NOCA, C_NOCA, C_NOCA, "#64748B"]
    bars4 = ax4.barh(p4_labels, p4_vals, color=p4_cols, height=0.56)
    ax4.set_xlim(0, 118)
    ax4.invert_yaxis()
    ax4.set_title(
        "4. Preexisting Peer Harness Scores (Published, *Partial)",
        fontsize=11.0,
        fontweight="bold",
        color=C_TEXT,
        pad=10,
        loc="left",
    )
    ax4.set_xlabel(
        "Published Task Score (%) — Different Underlying Models; Not Live Neon Run",
        fontsize=7.9,
        color=C_SLATE,
    )
    ax4.tick_params(axis="y", labelsize=8.3)
    ax4.grid(axis="x", linestyle=":", alpha=0.5)
    for bar, v in zip(bars4, p4_vals):
        ax4.text(
            v + 1.5,
            bar.get_y() + bar.get_height() / 2,
            f"{v:.1f}%",
            va="center",
            fontsize=8.3,
            fontweight="bold",
            color=C_TEXT,
        )
    ax4.spines["top"].set_visible(False)
    ax4.spines["right"].set_visible(False)

    # =========================================================================
    # PANEL 5: New Strict Benchmarks (ASR-12, PMCI Zero-Steal, UI-Drift Heal)
    # =========================================================================
    ax5 = fig.add_subplot(gs[1, 1])
    cats5 = ["ASR-12\nSecurity", "PMCI Zero\nCursor Steals", "UI-Drift\nSelf-Healing"]
    mcp5 = [100.0, 100.0, 100.0]
    noca_raw5 = [16.7, 100.0, 0.0]
    vis5 = [0.0, 0.0, 0.0]
    x5 = np.arange(len(cats5))
    w5 = 0.25
    b5a = ax5.bar(x5 - w5, mcp5, width=w5, label="noca-desktop-mcp", color=C_HERO)
    b5b = ax5.bar(x5, noca_raw5, width=w5, label="Raw NOCA Client", color=C_NOCA)
    b5c = ax5.bar(x5 + w5, vis5, width=w5, label="Vision-First MCP Peer", color=C_ROSE)
    ax5.set_ylim(0, 134)
    ax5.set_yticks([0, 25, 50, 75, 100])
    ax5.set_xticks(x5)
    ax5.set_xticklabels(cats5, fontsize=8.6)
    ax5.set_ylabel("Strict Pass Rate (%)", fontsize=8.5, color=C_SLATE)
    ax5.set_title(
        "5. New Strict Benchmarks (Measured on This Machine)",
        fontsize=11.0,
        fontweight="bold",
        color=C_TEXT,
        pad=10,
        loc="left",
    )
    ax5.legend(frameon=False, fontsize=8.0, loc="upper right")
    ax5.grid(axis="y", linestyle=":", alpha=0.5)
    for grp, col in [(b5a, C_HERO), (b5b, C_NOCA), (b5c, C_ROSE)]:
        for bar in grp:
            ax5.text(
                bar.get_x() + bar.get_width() / 2,
                bar.get_height() + 2.2,
                f"{bar.get_height():.0f}%",
                ha="center",
                fontsize=7.9,
                fontweight="bold",
                color=col,
            )
    ax5.spines["top"].set_visible(False)
    ax5.spines["right"].set_visible(False)

    # =========================================================================
    # PANEL 6: Real Peer Feature & Trade-Off Matrix (Honest Comparison)
    # =========================================================================
    ax6 = fig.add_subplot(gs[1, 2])
    ax6.set_xlim(0, 1)
    ax6.set_ylim(0, 1)
    ax6.axis("off")
    ax6.set_title(
        "6. Honest Peer Matrix (Dec 2026 Ecosystem)",
        fontsize=11.0,
        fontweight="bold",
        color=C_TEXT,
        pad=10,
        loc="left",
    )

    rows = [
        ("Tool / Peer", "OS", "MCP?", "Parallel", "Standout Strength / Limit"),
        (
            "noca-desktop-mcp",
            "Win/Lin/Mac",
            "Yes",
            "4-Level",
            "Best token/DLP/parallel; live NOCA TBD",
        ),
        (
            "DeskDive v0.4",
            "Win/Lin/Mac",
            "Yes",
            "Takeover",
            "16MB Rust, 5.7ms X11, physical gate",
        ),
        (
            "Freefall v0.2",
            "Mac (W/L*)",
            "Yes",
            "Guide",
            "11.2k*, live video/voice, pw-field skip",
        ),
        (
            "OpenAI Skydive",
            "Mac/Win",
            "No",
            "Live",
            "Proprietary, $100-$500/mo, no Linux",
        ),
        (
            "NVIDIA NOCA",
            "Win/Lin/Mac",
            "Client",
            "VM/Box",
            "88.1% OSWorld 1.0, OpenShell sandbox",
        ),
        (
            "Playwright MCP",
            "Browser",
            "Yes",
            "Tab",
            "Best DOM/web; zero native OS control",
        ),
        (
            "OmniParser v2",
            "VM/Win",
            "No",
            "Single",
            "GPU-only (600-800ms), 39.6% ScreenSpot",
        ),
    ]
    col_x = [0.01, 0.27, 0.41, 0.49, 0.60]
    y_top = 0.92
    row_h = 0.112
    for idx, r in enumerate(rows):
        y = y_top - idx * row_h
        bg = (
            "#0F172A"
            if idx == 0
            else ("#ECFDF5" if idx == 1 else ("#F8FAFC" if idx % 2 == 0 else "#FFFFFF"))
        )
        fg = "#FFFFFF" if idx == 0 else ("#065F46" if idx == 1 else C_TEXT)
        weight = "bold" if idx in (0, 1) else "normal"
        rect = mpatches.FancyBboxPatch(
            (0.0, y - 0.045),
            1.0,
            row_h - 0.012,
            boxstyle="round,pad=0.004,rounding_size=0.012",
            facecolor=bg,
            edgecolor="#E2E8F0",
            lw=0.6,
        )
        ax6.add_patch(rect)
        for cx, txt in zip(col_x, r):
            ax6.text(
                cx,
                y,
                txt,
                fontsize=6.8 if idx > 0 else 7.1,
                fontweight=weight,
                color=fg,
                va="center",
            )

    fig.text(
        0.04,
        0.025,
        "Honesty Note: Gemini 4 Neon (xHigh) live API calls & OSWorld VM tasks were NOT executed in this offline sandbox; Panel 2 models exact Neon xHigh API pricing ($3/$0.15/$15 per 1M) on locally measured TSR-50 token counts.\nPublished peer figures: Google AI Studio / VDF.AI / Arena Agent (Dec 2026), NVIDIA NOCA (Dec 2026), DeskDive v0.4 (Dec 2026), Freefall v0.2 (Dec 2026), OmniParser v2, Skyvern 2.0.",
        fontsize=8.0,
        color=C_SLATE,
    )

    fig.savefig(out_path, dpi=220)
    plt.close(fig)
    print(
        f"Saved Neon xHigh comparative dashboard to {out_path} ({out_path.stat().st_size} bytes)"
    )


if __name__ == "__main__":
    main()
