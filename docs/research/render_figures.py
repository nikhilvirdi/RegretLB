"""Render the research report figures from fingerprinted, archived summaries."""

import argparse
import csv
import hashlib
import io
import json
import os
from collections import defaultdict
from pathlib import Path
from statistics import mean, median

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.colors import LogNorm
from matplotlib.lines import Line2D
from matplotlib.patches import Patch

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
HOLDOUT = "independent-validation/20261211-holdout/"
INPUTS = {
    "pilot": (
        "analysis/matched-campaigns/20261115T195918Z-3a339f77/statistics.csv",
        "0dcc3fd1d874bc1210a9143250921eafb89d96021566b505c1a710469aa29576",
    ),
    "pending": (
        "pending-aware-evaluation/20261120T125837Z-6121e147/analysis/trial-results.json",
        "d597a35d00243528f2f490b3131f8770aa109b6667eb108d42805ae5643c2294",
    ),
    "cdf": (
        "learning-ablation-screening/20261121T213739Z-50d9b8d1/CDF_POINTS.csv",
        "9979b5d637f4689130fd051ee23466872025829e6e09256570f1694a19c83955",
    ),
    "replication": (
        "learning-ablation-replication/20261122T002751Z-84af7b52/continuation-001/analysis-view/TRIAL_METRICS.csv",
        "e089afeb5157a9389586b7d4367c2b653ca247d9bd05a8be1ba4d91e01398559",
    ),
    "protocol": (
        HOLDOUT + "PROTOCOL.json",
        "69522c3c3b61d9a1913beaa77ffe9f96882a215c58d781f6ac70aadec8ae1a56",
    ),
    "statistics": (
        HOLDOUT + "STATISTICS.json",
        "867dc400fc2c39f28e21f42ca5512199ac95475485e9c938aa3eb7bb6e4571c9",
    ),
    "client": (
        HOLDOUT + "CLIENT_OUTCOMES.csv",
        "5440e087a2858c49aad1b199eddb091714357c0b458f5b6bf994a079131943e1",
    ),
    "backend": (
        HOLDOUT + "BACKEND_OUTCOMES.csv",
        "a765f17d82984d6c7f90ff91aff07e96084aa7536ffbd8a5b59d31ec1039a411",
    ),
}
FIRST = "first-eligible"
ROUND = "round-robin"
LEAST = "least-requests"
P2C = "p2c"
P2C_PEAK = "p2c-peak-ewma"
UCB1 = "ucb1"
WINDOW = "sliding-window-ucb"
DISCOUNTED = "discounted-ucb"
PENDING = "sliding-window-ucb-pending"
MEAN = "sliding-window-mean-pending"
FULL = "full-scan-peak-ewma"
FAILURE = "failure-aware-full-scan-peak-ewma"
LABELS = {
    FIRST: "First Eligible",
    ROUND: "Round Robin",
    LEAST: "Least Requests",
    P2C: "P2C",
    P2C_PEAK: "P2C + Peak EWMA",
    UCB1: "UCB1",
    WINDOW: "Sliding-Window UCB",
    DISCOUNTED: "Discounted UCB",
    PENDING: "Pending-Aware SW-UCB",
    MEAN: "Mean-Only Pending",
    FULL: "Full-Scan Peak EWMA",
    FAILURE: "Failure-Aware Full-Scan",
}
COLORS = {
    LEAST: "#586575",
    P2C_PEAK: "#865509",
    WINDOW: "#972C57",
    PENDING: "#664293",
    MEAN: "#006B62",
    FULL: "#22559C",
    FAILURE: "#A55012",
}
MARKERS = {LEAST: "s", P2C_PEAK: "P", WINDOW: "X", PENDING: "^", MEAN: "o", FULL: "D", FAILURE: "v"}
FINAL_POLICIES = (MEAN, FULL, PENDING, LEAST)
INK = "#18263C"
MUTED = "#435670"
GRID = "#D9E2EC"
WARNING = "#A55012"


def read_verified(root, name, expected_sha):
    path = root / name
    if os.name == "nt":
        path = Path("\\\\?\\" + str(path))
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != expected_sha:
        raise ValueError(f"Archive checksum mismatch for {name}")
    if path.suffix == ".json":
        return json.loads(data)
    return list(csv.DictReader(io.StringIO(data.decode("utf-8-sig"), newline="")))


def theme():
    plt.rcParams.update({
        # Retain the salt so published SVG element IDs remain reproducible.
        "svg.hashsalt": "self-balancing-router-research",
        "svg.fonttype": "none",
        "font.family": "DejaVu Sans",
        "font.size": 10,
        "text.color": INK,
        "axes.labelcolor": INK,
        "xtick.color": MUTED,
        "ytick.color": MUTED,
        "axes.edgecolor": GRID,
        "axes.spines.top": False,
        "axes.spines.right": False,
        "axes.facecolor": "#F8FAFC",
        "axes.axisbelow": True,
        "grid.color": GRID,
        "grid.linewidth": 0.75,
        "figure.facecolor": "white",
        "savefig.facecolor": "white",
        "legend.frameon": False,
        "legend.fontsize": 9,
    })


def title(fig, text):
    fig.set_label(text)
    fig.suptitle(text, color=INK, fontweight="bold", fontsize=15, x=0.02, ha="left")


def panel(ax, text):
    ax.set_title(text, fontsize=10, loc="left", pad=10, fontweight="bold")


def plot_legend(fig, policies, columns, line_styles=None):
    if line_styles is None:
        handles = [Line2D([0], [0], color=COLORS[p], marker=MARKERS[p], linestyle="none",
                          markersize=5, label=LABELS[p]) for p in policies]
    else:
        handles = [Line2D([0], [0], color=COLORS[p], linestyle=style, lw=1.8, label=LABELS[p])
                   for p, style in zip(policies, line_styles, strict=True)]
    fig.legend(handles=handles, loc="outside lower center", ncols=columns)


def grouped_rows(rows, key, policies, expected, is_selected):
    groups = {p: [] for p in policies}
    for row in rows:
        if is_selected(row):
            groups[row[key]].append(row)
    if any(len(group) != expected for group in groups.values()):
        raise ValueError(f"Unexpected cohort size, expected {expected} rows per policy")
    return groups


def archive_studies(rows):
    scenario_ids = ("scenario_2_heterogeneous", "scenario_3_sudden_degradation", "scenario_8_degradation_recovery")
    scenario_labels = ("Stable\nheterogeneous", "Sudden\ndegradation", "Degradation\nand recovery")
    policies = (FIRST, ROUND, LEAST, P2C, P2C_PEAK, UCB1, WINDOW, DISCOUNTED)
    cohort = {(r["metric"], r["policy"], r["scenario"]): float(r["median"]) for r in rows
              if r["level"] == "aggregate" and r["scope"] == "whole" and r["n"] == "3"
              and r["metric"] in {"p95_ms", "p99_ms"}}
    fig, axes = plt.subplots(1, 2, figsize=(10.4, 5.2), sharey=True, layout="constrained")
    title(fig, "Early policy comparisons")
    norm = LogNorm(vmin=20, vmax=3200)
    for ax, (metric, label) in zip(axes, (("p95_ms", "Successful p95"), ("p99_ms", "Successful p99")), strict=True):
        panel(ax, label)
        matrix = [[cohort[metric, p, case] for case in scenario_ids] for p in policies]
        image = ax.pcolormesh(matrix, cmap="YlGnBu", norm=norm)
        for y, row in enumerate(matrix):
            for x, value in enumerate(row):
                ax.text(x + 0.5, y + 0.5, f"{value:,.0f}", ha="center", va="center",
                        color=INK if norm(value) < 0.64 else "white", fontsize=10, fontweight="medium")
        ax.set_xticks([index + 0.5 for index in range(len(scenario_ids))], scenario_labels)
        ax.set_yticks([index + 0.5 for index in range(len(policies))], [LABELS[p] for p in policies])
        ax.set_ylim(len(policies), 0)
        ax.xaxis.tick_top()
        ax.tick_params(axis="both", length=0)
    scale = fig.colorbar(image, ax=axes, fraction=0.049, pad=0.03)
    scale.solids.set_rasterized(False)
    scale.set_label("Milliseconds (log color scale)")
    return fig


def pending_trajectory(rows):
    policies = (WINDOW, PENDING, LEAST, P2C_PEAK)
    line_styles = ("-", "--", "-.", ":")
    cohort = grouped_rows(rows, "policy", policies, 3, lambda r: r["category"] == "comparison")
    edges = list(range(0, 161, 5))
    fig, axes = plt.subplots(2, 1, figsize=(10.6, 6.0), sharex=True, layout="constrained")
    title(fig, "Pending feedback and routing through a delay step")
    for ax, key, label, multiplier in (
        (axes[0], "a_share", "A assignment share (%)", 100),
        (axes[1], "a_pending_peak", "A peak pending count", 1),
    ):
        ax.axvspan(40, 100, color="#E8EEF5", zorder=0)
        ax.axvline(40, color=MUTED, linewidth=1, linestyle=":")
        ax.axvline(100, color=MUTED, linewidth=1, linestyle=":")
        for p, linestyle in zip(policies, line_styles, strict=True):
            bins = [r["bins"] for r in cohort[p]]
            if any([b["start_s"] for b in run] + [run[-1]["end_s"]] != edges for run in bins):
                raise ValueError("Unexpected pending-study observation windows")
            values = [multiplier * median(item[key] for item in block)
                      for block in zip(*bins, strict=True)]
            ax.stairs(values, edges, baseline=None, color=COLORS[p], linestyle=linestyle, linewidth=2)
        ax.set_ylabel(label)
        ax.set_xlim(0, 160)
        ax.set_xticks([0, 20, 40, 60, 80, 100, 120, 140, 160])
        ax.set_ylim(bottom=0)
        ax.grid(axis="y")
    axes[0].text(70, 0.92, "Nominal degradation window", transform=axes[0].get_xaxis_transform(),
                 ha="center", fontsize=9, color=MUTED)
    axes[-1].set_xlabel("Time since workload start (s)")
    plot_legend(fig, policies, columns=2, line_styles=line_styles)
    return fig


def screening_distribution(rows):
    groups = defaultdict(list)
    for r in rows:
        groups[r["policy"], float(r["probability"])].append(float(r["latency_ms"]))
    if set(p for p, _ in groups) != set(FINAL_POLICIES) or any(len(v) != 3 for v in groups.values()):
        raise ValueError("Expected three archived quantile points per policy and probability")
    fig, axes = plt.subplots(1, 2, figsize=(10.5, 4.9), layout="constrained")
    title(fig, "Successful-request latency distribution")
    tail_percentiles = (95, 97, 98, 99, 99.5, 99.9, 100)
    for ax, probability_range in zip(axes, ((0.01, 0.95), (0.95, 1.0)), strict=True):
        for p in FINAL_POLICIES:
            values = sorted((q * 100, median(data)) for (policy, q), data in groups.items()
                            if p == policy and probability_range[0] <= q <= probability_range[1])
            if probability_range[0] == 0.95:
                selected = dict(values)
                values = [(index, selected[q]) for index, q in enumerate(tail_percentiles)]
            x, y = zip(*values, strict=True)
            ax.plot(x, y, marker=MARKERS[p], color=COLORS[p], linestyle="none",
                    markersize=3 if probability_range[0] < 0.95 else 5, alpha=0.85)
        ax.set_xlabel("Empirical percentile (%)")
        ax.grid(axis="y")
        ax.set_ylim(bottom=0)
    axes[0].set_ylabel("HTTP 200 duration (ms)")
    axes[1].set_ylabel("HTTP 200 duration (ms)")
    axes[1].set_xticks(range(len(tail_percentiles)), [str(q) for q in tail_percentiles])
    axes[1].set_xlabel("Selected empirical percentiles (%)")
    panel(axes[0], "Body of the distribution")
    panel(axes[1], "Upper tail, including the trial maximum")
    plot_legend(fig, FINAL_POLICIES, columns=2)
    return fig


def replication(rows):
    cohort = grouped_rows(rows, "policy", FINAL_POLICIES, 12, lambda r: r["phase"] == "whole")
    for p in FINAL_POLICIES:
        if len({r["seed"] for r in cohort[p]}) != 12:
            raise ValueError("Replication requires distinct matched-block seeds")
    fig, axes = plt.subplots(1, 2, figsize=(11.0, 5.2), layout="constrained")
    title(fig, "Independent replication at 140 requests/s")
    metrics = ("mean_successful_latency_ms", "p95_ms", "p99_ms", "p99_9_ms")
    for p in FINAL_POLICIES:
        y = [median(float(r[k]) for r in cohort[p]) for k in metrics]
        axes[0].plot(range(len(metrics)), y, color=COLORS[p], marker=MARKERS[p], ms=6,
                     linestyle="none")
    axes[0].set_xticks(range(len(metrics)), ["Mean", "p95", "p99", "p99.9"])
    axes[0].set_ylabel("HTTP 200 duration (ms)")
    axes[0].set_ylim(bottom=0)
    panel(axes[0], "Typical latency and tails")
    axes[0].grid(axis="y")
    for y, p in enumerate(FINAL_POLICIES):
        good = median(float(r["goodput_200_rps"]) for r in cohort[p])
        successful = median(float(r["successful_rps"]) for r in cohort[p])
        axes[1].plot([good, successful], [y, y], lw=2, color=COLORS[p], alpha=0.55)
        axes[1].scatter([good], [y], color=COLORS[p], marker=MARKERS[p], zorder=3, s=45)
        axes[1].scatter([successful], [y], facecolor="white", edgecolor=COLORS[p], marker=MARKERS[p], zorder=3, s=45)
    axes[1].axvline(140, color=MUTED, linestyle=":", lw=1)
    axes[1].set_yticks(range(len(FINAL_POLICIES)), [LABELS[p] for p in FINAL_POLICIES])
    axes[1].invert_yaxis()
    axes[1].set_xlim(128, 141.5)
    axes[1].set_xlabel("Completed requests/s (detail view)")
    axes[1].grid(axis="x")
    panel(axes[1], "200 ms goodput (filled) and all HTTP 200s (open)")
    plot_legend(fig, FINAL_POLICIES, columns=2)
    return fig


def confirmatory_effects(plan, stats):
    groups = (
        ("Mean reduction (ms)", ["A_mean", "D_mean"]),
        ("p99.9 reduction (ms)", ["A_tail", "C_tail", "D_tail"]),
        ("Rate increase (percentage points)", ["B_success", "B_goodput", "C_goodput", "D_goodput"]),
    )
    labels = {
        "A_mean": "A · Mean", "D_mean": "D · Mean", "A_tail": "A · p99.9",
        "C_tail": "C · p99.9", "D_tail": "D · p99.9", "B_success": "B · HTTP 200",
        "B_goodput": "B · 200 ms", "C_goodput": "C · 200 ms", "D_goodput": "D · 200 ms",
    }
    hypotheses = {h["id"]: h for h in plan["hypotheses"]}
    if set(hypotheses) != set(stats) or sum(r["replicated"] for r in stats.values()) != 8:
        raise ValueError("Unexpected confirmatory family")
    fig, axes = plt.subplots(3, 1, figsize=(10.0, 7.4), layout="constrained",
                             height_ratios=[2.25, 3.0, 3.8])
    title(fig, "Held-out effects against their practical margins")
    for ax, (label, order) in zip(axes, groups, strict=True):
        margin = hypotheses[order[0]]["margin"]
        ax.axvline(margin, color=MUTED, linestyle="--", linewidth=1.2)
        for y, name in enumerate(order):
            h, row = hypotheses[name], stats[name]
            if row["blocks"] != 12 or row["practical_margin"] != margin or h["margin"] != margin:
                raise ValueError(f"Inconsistent statistical inputs for {name}")
            value = h["direction"] * row["mean_difference"]
            lo, hi = sorted(h["direction"] * q for q in row["bootstrap_95_mean"])
            color = (COLORS[FULL] if "tail" in name else COLORS[MEAN]) if row["replicated"] else WARNING
            ax.errorbar(value, y, xerr=[[value - lo], [hi - value]], fmt="o" if row["replicated"] else "D",
                        color=color, markerfacecolor=color if row["replicated"] else "white",
                        linewidth=2.2, capsize=3, markersize=6, zorder=3)
        ax.set_yticks(range(len(order)), [labels[key] for key in order])
        ax.set_ylim(len(order) - 0.55, -0.5)
        ax.set_xlim(left=0)
        ax.set_xlabel(label)
        ax.grid(axis="x")
    return fig


def eligible_failures(client, backend):
    policies = (MEAN, FAILURE, FULL)

    def select(rows, phase, backend_name=None):
        return grouped_rows(rows, "policy", policies, 12,
                            lambda r: r["category"] == "comparison" and r["workload"] == "B"
                            and r["phase"] == phase and (backend_name is None or r["backend"] == backend_name))

    affected = select(client, "affected")
    partial, sustained = select(backend, "partial", "backend-a"), select(backend, "sustained", "backend-a")
    fig, axes = plt.subplots(1, 3, figsize=(12.2, 4.8), sharey=True, layout="constrained")
    title(fig, "Eligible faults at 80 requests/s")
    for y, p in enumerate(policies):
        first = mean(float(r["success_pct"]) for r in affected[p])
        axes[0].barh(y, first, height=0.55, color=COLORS[p])
        axes[0].text(first + 2, y, f"{first:.1f}%", va="center", fontsize=9)
        good = mean(float(r["goodput_200_rps"]) for r in affected[p])
        axes[1].barh(y, good, height=0.55, color=COLORS[p])
        axes[1].text(good + 1.5, y, f"{good:.1f}", va="center", fontsize=9)
        before = mean(float(r["share_pct"]) for r in partial[p])
        after = mean(float(r["share_pct"]) for r in sustained[p])
        axes[2].plot([before, after], [y, y], color=COLORS[p], linewidth=1.5, alpha=0.6)
        axes[2].scatter([before], [y], facecolor="white", edgecolor=COLORS[p], marker=MARKERS[p], s=50, zorder=3)
        axes[2].scatter([after], [y], color=COLORS[p], marker=MARKERS[p], s=50, zorder=3)
    for ax, lim in zip(axes, (108, 85, 100), strict=True):
        ax.set_xlim(0, lim)
        ax.grid(axis="x")
    axes[0].axvline(90, color=INK, linestyle="--", linewidth=1)
    axes[0].set_yticks(range(len(policies)), [LABELS[p] for p in policies])
    axes[0].invert_yaxis()
    panel(axes[0], "HTTP 200 rate")
    panel(axes[1], "Deadline goodput")
    panel(axes[2], "Backend A traffic share")
    axes[0].set_xlabel("Fault-window HTTP 200 (%)")
    axes[1].set_xlabel("HTTP 200 within 200 ms (requests/s)")
    axes[2].set_xlabel("A assignments (%)\nPartial faults (open), sustained faults (filled)")
    return fig


def congestion_and_recovery(client, backend):
    policies = (MEAN, FULL)
    hatches = ("", "//")
    cases = ("A", "C", "D")
    panels = (
        (backend, "backend-a", "transition", "queue_mean", "A at degradation onset", "Mean waiting requests"),
        (backend, "backend-b", "affected", "queue_mean", "B during degradation", "Mean waiting requests"),
        (client, None, "recovery_first10", "scheduled_slo_200_pct", "First 10 s after reset",
         "100% minus scheduled compliance (pp)"),
    )
    fig, axes = plt.subplots(1, 3, figsize=(11.5, 4.8), layout="constrained")
    title(fig, "Congestion and recovery across the delay workloads")
    for ax, (rows, backend_name, phase, field, heading, ylabel) in zip(axes, panels, strict=True):
        for case_index, case in enumerate(cases):
            subset = grouped_rows(rows, "policy", policies, 12,
                                  lambda r: r["category"] == "comparison" and r["workload"] == case
                                  and r["phase"] == phase and (backend_name is None or r["backend"] == backend_name))
            for p, offset, hatch in zip(policies, (-0.18, 0.18), hatches, strict=True):
                estimate = mean(float(r[field]) for r in subset[p])
                if backend_name is None:
                    estimate = 100 - estimate
                ax.bar(case_index + offset, estimate, width=0.31, color=COLORS[p], hatch=hatch,
                       edgecolor=COLORS[p] if not hatch else "white", linewidth=0.8)
        ax.set_xticks(range(len(cases)), cases)
        ax.set_xlabel("Held-out workload")
        ax.set_ylabel(ylabel)
        ax.set_ylim(bottom=0)
        ax.grid(axis="y")
        panel(ax, heading)
    handles = [Patch(facecolor=COLORS[p], hatch=hatch, edgecolor="white", label=LABELS[p])
               for p, hatch in zip(policies, hatches, strict=True)]
    fig.legend(handles=handles, loc="outside lower center", ncols=2)
    return fig


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--results", type=Path, default=ROOT / "experiments/results",
                        help="Path to an authorized copy of the experiment results tree")
    parser.add_argument("--output", type=Path, default=HERE / "figures",
                        help="Directory for the report SVGs")
    args = parser.parse_args()
    results, output = args.results.resolve(), args.output.resolve()
    if output.is_relative_to(results):
        parser.error("The figure output directory must be outside the evidence tree.")
    theme()
    data = {key: read_verified(results, *spec) for key, spec in INPUTS.items()}
    renderers = [
        ("early-policy-comparisons", archive_studies, ("pilot",)),
        ("pending-routing-trajectory", pending_trajectory, ("pending",)),
        ("screening-latency-distribution", screening_distribution, ("cdf",)),
        ("replication-latency-and-goodput", replication, ("replication",)),
        ("heldout-paired-effects", confirmatory_effects, ("protocol", "statistics")),
        ("heldout-eligible-faults", eligible_failures, ("client", "backend")),
        ("heldout-congestion-recovery", congestion_and_recovery, ("client", "backend")),
    ]
    output.mkdir(parents=True, exist_ok=True)
    for name, renderer, keys in renderers:
        fig = renderer(*(data[k] for k in keys))
        fig.savefig(output / (name + ".svg"), format="svg", metadata={"Date": None, "Title": fig.get_label()})
        plt.close(fig)
        print(name + ".svg")


if __name__ == "__main__":
    main()
