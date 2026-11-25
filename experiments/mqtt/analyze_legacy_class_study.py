"""Plot the measurable individual results of legacy_class_study."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.font_manager import FontProperties, fontManager
from matplotlib.patches import Patch

EMPTY_IMPLEMENTATIONS = {
    "MQTTConnectAddPasswordOptional", "MQTTConnectAddUsernameOptional", "MQTTConnectAddWillOptional",
    "MQTTPublishAddPacket_id_optional",
}
DERIVED_FIELDS = {"MQTTConnectMutateRemainingLength", "MQTTPublishMutateProperty_length",
                  "MQTTPublishMutateRemaining_length"}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    opts = parser.parse_args()
    root = opts.output.resolve()
    config = json.loads((root / "config.json").read_text())
    rows = json.loads((root / "results.json").read_text())
    groups = {k: {tuple(x) for x in v} for k, v in json.loads((root / "branch_sets.json").read_text()).items()}
    random = next((r for r in rows if r["key"] == "00/random" and r["valid"]), None)
    if not random:
        raise RuntimeError("The seed=123 random baseline did not complete")
    baseline = groups[random["key"]]
    controls = {r["wave"]: r for r in rows if r["label"] == "control" and r["valid"]}
    singles = [r.copy() for r in rows if r["seed"] == 123 and len(r["selected"]) == 1]
    seen = {r["label"] for r in singles}
    for name in config["selected"]:
        if name not in seen:
            singles.append({"label": name, "selected": [name], "valid": False,
                            "not_started": True, "legacy_calls": {name: 0}})
    active = [r for r in singles if r["valid"] and sum(r["legacy_calls"].values()) > 0]
    for row in singles:
        calls = sum(row["legacy_calls"].values())
        row["known_empty"] = row["label"] in EMPTY_IMPLEMENTATIONS
        row["derived_field"] = row["label"] in DERIVED_FIELDS
        row["status"] = ("未测试" if row.get("not_started") else
                         "完成" if row["valid"] and calls else ("未触发" if row["valid"] else "提前退出"))
        if row["status"] == "完成":
            own = groups[row["key"]] - baseline
            others = set().union(*(groups[r["key"]] for r in active if r["key"] != row["key"]))
            row["new_vs_random"] = len(own)
            row["exclusive_among_classes"] = len(own - others)
            control = controls.get(row["wave"])
            row["new_vs_same_phase"] = len(groups[row["key"]] - groups[control["key"]]) if control else None
        else:
            row["new_vs_random"] = row["exclusive_among_classes"] = row["new_vs_same_phase"] = None
    singles.sort(key=lambda r: (r["new_vs_random"] is not None, r["new_vs_random"] or 0), reverse=True)
    summary = {"baseline_key": random["key"], "baseline_branches": len(baseline), "classes": singles,
               "concentrations": [], "confirmation": []}
    all_new = set().union(*(groups[r["key"]] - baseline for r in active))
    for n in dict.fromkeys((1, 3, 5, 10, len(active))):
        if n > len(active):
            continue
        chosen = [r for r in singles if r["status"] == "完成"][:n]
        unique = set().union(*(groups[r["key"]] - baseline for r in chosen))
        summary["concentrations"].append({"top_n": n, "new_union": len(unique), "all_new_union": len(all_new)})
    confirmation = [r for r in rows if r["seed"] == 456]
    confirm_random = next((r for r in confirmation if r["label"] == "random" and r["valid"]), None)
    for row in confirmation:
        row["new_vs_random"] = len(groups[row["key"]] - groups[confirm_random["key"]]) if row["valid"] and confirm_random else None
        summary["confirmation"].append(row)
    (root / "analysis.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n")

    font_path = subprocess.check_output(["fc-match", "-f", "%{file}", "PingFang SC"], text=True).strip()
    fontManager.addfont(font_path)
    font = FontProperties(fname=font_path)
    plt.rcParams.update({"font.family": font.get_name(), "axes.unicode_minus": False, "svg.fonttype": "none"})
    height = max(11, 2.8 + len(singles) * 0.34)
    fig, ax = plt.subplots(figsize=(16, height), facecolor="white")
    fig.subplots_adjust(left=0.30, right=0.81, top=0.88, bottom=0.12)
    maximum = max([r["new_vs_random"] or 0 for r in singles] + [10])
    extent = max(10, maximum * 1.20)
    for i, row in enumerate(singles):
        if row["status"] == "完成":
            unique = row["exclusive_among_classes"]
            if row["known_empty"]:
                ax.barh(i, row["new_vs_random"], color="#e5b36a", hatch="///", edgecolor="#986b36", height=0.68)
            else:
                ax.barh(i, unique, color="#087b83", height=0.68)
                ax.barh(i, row["new_vs_random"] - unique, left=unique, color="#a9dadd", height=0.68)
            ax.text(row["new_vs_random"] + extent * 0.01, i, str(row["new_vs_random"]), va="center", fontsize=8.7)
        else:
            ax.text(extent * 0.01, i, row["status"], va="center", fontsize=8.7, color="#a15843")
        call = sum(row["legacy_calls"].values())
        same = row["new_vs_same_phase"]
        ax.text(1.035, i, f"{call:,}", transform=ax.get_yaxis_transform(), va="center", ha="right", fontsize=8.3)
        ax.text(1.18, i, str(same) if same is not None else "—", transform=ax.get_yaxis_transform(), va="center", ha="right", fontsize=8.3)
    ax.set_yticks(range(len(singles)), [r["label"].removeprefix("MQTT") +
        ("  [空实现]" if r["known_empty"] else "  [relation]" if r["derived_field"] else "")
        for r in singles], fontsize=8.3)
    ax.invert_yaxis()
    ax.set_xlim(0, extent)
    ax.set_xlabel("相对随机策略新增分支数")
    ax.xaxis.grid(True, color="#d9e3e3")
    ax.set_axisbelow(True)
    ax.tick_params(axis="both", length=0, pad=7)
    for spine in ax.spines.values():
        spine.set_visible(False)
    ax.text(1.035, 1.012, "调用次数", transform=ax.transAxes, ha="right", va="bottom", fontsize=9)
    ax.text(1.18, 1.012, "两阶段对照差集", transform=ax.transAxes, ha="right", va="bottom", fontsize=9)
    completed = sum(row["status"] in {"完成", "未触发"} for row in singles)
    fig.text(0.04, 0.966, f"旧版 MQTT：逐个变异器的新增分支（已完成 {completed}/{len(config['selected'])} 类）", fontsize=19, fontweight="bold", color="#143b40")
    budget = f"每组 {config['iterations']} 次迭代" if config["iterations"] else f"每组 {config['seconds']} 秒"
    fig.text(0.04, 0.941, f"每类单独启用，保留内置随机变异；独立容器、{budget}；随机基线 {len(baseline):,} 条分支。", fontsize=10.5)
    fig.text(0.04, 0.918, "条长 = 单类测试命中而随机基线未命中的分支；深色为其他有效单类测试均未命中的部分。", fontsize=10)
    fig.legend(handles=[Patch(facecolor="#087b83", label="其他类未命中"), Patch(facecolor="#a9dadd", label="其他类也命中"),
                        Patch(facecolor="#e5b36a", hatch="///", edgecolor="#986b36", label="空实现：背景差异")],
               loc="upper left", bbox_to_anchor=(0.04, 0.90), ncol=3, frameon=False, fontsize=10)
    fig.text(0.04, 0.07, "新增分支是覆盖集合差异，不等于变异器的因果贡献。多个类可能命中同一分支，不能把条长相加。", fontsize=9.2)
    fig.text(0.04, 0.047, "单类与随机基线分别采用 TwoPhaseRandom 和 Random；两阶段对照列可辅助观察调度与背景影响。", fontsize=9.2)
    fig.text(0.04, 0.024, "每类一次筛选；relation 字段受回算影响，需结合字段日志分析；尚未复核第二随机种子。", fontsize=9.2)
    fig.savefig(root / "class-coverage.png", dpi=180)
    fig.savefig(root / "class-coverage.svg")
    print(root / "class-coverage.png")
    print(json.dumps(summary["concentrations"], ensure_ascii=False))


if __name__ == "__main__":
    main()
