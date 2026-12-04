"""Draw the result charts used in the README from the saved benchmark files.

uv run --extra charts python -m scripts.makeCharts
"""

from __future__ import annotations

import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt

RESULTS = Path("evaluations/results")
OUT = Path("docs/images")
BLUE, GREY, ORANGE = "#2f6db5", "#9aa5b1", "#d9822b"


def load(name: str) -> dict:
    return json.loads((RESULTS / name).read_text())


def style(ax: plt.Axes, title: str) -> None:
    ax.set_title(title, loc="left", fontsize=11, fontweight="bold")
    ax.set_ylim(0, 1.05)
    ax.spines[["top", "right"]].set_visible(False)
    ax.grid(axis="y", alpha=0.25)
    ax.set_axisbelow(True)


def labelBars(ax: plt.Axes, bars) -> None:
    for bar in bars:
        ax.text(
            bar.get_x() + bar.get_width() / 2,
            bar.get_height() + 0.015,
            f"{bar.get_height():.2f}",
            ha="center",
            fontsize=9,
        )


def methods() -> None:
    standard = {r["method"]: r["metrics"]["top1"] for r in load("standard-re2ob-seed0/results.json")["results"]}
    agent2 = load("agent-rcaeval-re2ob-test.json")["summary"]["top1"]
    agent1 = load("agent-rcaeval-re2ob-test-v1-agentDecides.json")["summary"]["top1"]
    ranker = load("rankers-rcaeval-re2ob-test.json")["results"]["signatureRanking"]["top1"]
    rows = [
        ("Graph ranking\n(statistics)", standard["statisticalGraphRanking"], GREY),
        ("LLM only", standard["llmOnly"], GREY),
        ("First engine\n(LLM loop)", standard["tracebackFull"], GREY),
        ("LangGraph agent,\nmodel decides", agent1, ORANGE),
        ("LangGraph agent,\nranker decides", agent2, BLUE),
        ("Signature ranker\n(no LLM)", ranker, BLUE),
    ]
    fig, ax = plt.subplots(figsize=(9, 4.2))
    bars = ax.bar([r[0] for r in rows], [r[1] for r in rows], color=[r[2] for r in rows])
    labelBars(ax, bars)
    style(ax, "Top-1 root-cause accuracy on 36 held-out RE2-OB cases")
    ax.set_ylabel("top-1 accuracy")
    ax.tick_params(axis="x", labelsize=8)
    fig.tight_layout()
    fig.savefig(OUT / "methods.png", dpi=160)


def systems() -> None:
    files = {
        "RE2-OB\n(36 test cases)": "rankers-rcaeval-re2ob-test.json",
        "RE2-SS\n(90 cases)": "rankers-rcaeval-re2ss-all.json",
    }
    if (RESULTS / "rankers-rcaeval-re2tt-all-metrics.json").exists():
        files["RE2-TT\n(90 cases)"] = "rankers-rcaeval-re2tt-all-metrics.json"
    fig, ax = plt.subplots(figsize=(7, 4.2))
    width = 0.35
    for i, key in enumerate(("top1", "top3")):
        values = [load(f)["results"]["signatureRanking"][key] for f in files.values()]
        bars = ax.bar(
            [x + (i - 0.5) * width for x in range(len(files))],
            values,
            width,
            color=[BLUE, GREY][i],
            label=key.replace("top", "top-"),
        )
        labelBars(ax, bars)
    ax.set_xticks(range(len(files)), list(files))
    style(ax, "Signature ranker on each benchmark system")
    ax.legend(frameon=False, loc="lower right", bbox_to_anchor=(1, 1), ncol=2)
    fig.tight_layout()
    fig.savefig(OUT / "systems.png", dpi=160)


def robustness() -> None:
    checks = {
        "Start time\nas given": "rankers-rcaeval-re2ss-all.json",
        "Start 60 s\nlate": "rankers-rcaeval-re2ss-all-offset+60s-metrics.json",
        "Start 60 s\nearly": "rankers-rcaeval-re2ss-all-offset-60s-metrics.json",
        "Window before\nthe fault": "rankers-rcaeval-re2ss-all-placebo-metrics.json",
    }
    present = {k: v for k, v in checks.items() if (RESULTS / v).exists()}
    fig, ax = plt.subplots(figsize=(8, 4.2))
    top1 = [load(f)["results"]["signatureRanking"]["top1"] for f in present.values()]
    bars = ax.bar(
        list(present),
        top1,
        color=[BLUE] * (len(present) - 1) + [ORANGE] if "Window before\nthe fault" in present else BLUE,
    )
    labelBars(ax, bars)
    style(ax, "Signature ranker top-1 on RE2-SS when the start time is wrong")
    ax.set_ylabel("top-1 accuracy")
    fig.tight_layout()
    fig.savefig(OUT / "robustness.png", dpi=160)


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    methods()
    systems()
    robustness()
