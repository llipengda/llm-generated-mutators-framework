"""Render only the bar-chart portion of a completed legacy MQTT study."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.font_manager import FontProperties, fontManager


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    directory = args.directory.resolve()
    rows = json.loads((directory / "analysis.json").read_text())["classes"]
    font_path = subprocess.check_output(["fc-match", "-f", "%{file}", "PingFang SC"], text=True).strip()
    fontManager.addfont(font_path)
    plt.rcParams.update({"font.family": FontProperties(fname=font_path).get_name(),
                         "axes.unicode_minus": False, "svg.fonttype": "none"})
    fig, ax = plt.subplots(figsize=(28, 10), facecolor="white")
    fig.subplots_adjust(left=0.025, right=0.995, top=0.97, bottom=0.42)
    for index, row in enumerate(rows):
        if row["new_vs_random"] is None:
            continue
        unique = row["exclusive_among_classes"]
        total = row["new_vs_random"]
        ax.bar(index, unique, width=0.72, color="#087b83")
        ax.bar(index, total - unique, bottom=unique, width=0.72, color="#a9dadd")
        ax.text(index, total + 2, str(total), ha="center", va="bottom", fontsize=11, color="#344449")
    labels = [row["label"].removeprefix("MQTT") +
              ("  [relation]" if row.get("derived_field") else "") for row in rows]
    ax.set_xticks(range(len(rows)), labels, rotation=70, fontsize=11, ha="right", rotation_mode="anchor")
    ax.set_ylim(0, 220)
    ax.set_yticks(range(0, 201, 50))
    ax.yaxis.grid(True, color="#dce4e5", linewidth=0.8)
    ax.set_axisbelow(True)
    ax.tick_params(axis="y", left=False, labelleft=False)
    ax.tick_params(axis="x", length=0, pad=6, colors="#253a3e")
    for spine in ax.spines.values():
        spine.set_visible(False)
    fig.savefig(directory / "class-coverage-compact.png", dpi=220, facecolor="white")
    fig.savefig(directory / "class-coverage-compact.svg", facecolor="white")
    plt.close(fig)
    print(directory / "class-coverage-compact.png")


if __name__ == "__main__":
    main()
