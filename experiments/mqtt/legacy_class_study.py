"""Measure archived MQTT classes in isolation against Mosquitto coverage."""

from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime
import hashlib
import json
from pathlib import Path
import re
import shutil
import xml.etree.ElementTree as ET

from core.peach_sdk import compile_csharp
from experiments.mqtt import mqtt_fuzz

ROOT = mqtt_fuzz.ROOT
ARCHIVE = ROOT / "backups/workspace-cleanup-20261030/tmp/_peach/mqtt"
DATA_ELEMENTS = ROOT / "llm/peach/mqtt/DataElements/out/MQTTDataElements.dll"
RUNTIME = ROOT / "peach/sdk"
COMPAT = ROOT / "experiments/mqtt/legacy_compat.cs"
PATTERN = re.compile(r'\[Mutator\("([^"]+)"\)\]')
GROUPS = ("MQTTSubscribeMutators.cs", "MQTTConnectMutators.cs", "MQTTPublishMutators.cs")
Branch = tuple[str, str, str, str]


def branches(directory: Path) -> set[Branch]:
    result: set[Branch] = set()
    source = ""
    for line in (directory / "coverage/final.info").read_text().splitlines():
        if line.startswith("SF:"):
            source = line[3:]
        elif line.startswith("BRDA:"):
            location, block, branch, taken = line[5:].split(",")
            if taken != "-" and int(taken) > 0:
                result.add((source, location, block, branch))
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seconds", type=mqtt_fuzz.positive, default=120)
    parser.add_argument("--iterations", type=mqtt_fuzz.positive, help="smoke test instead of duration")
    parser.add_argument("--limit", type=mqtt_fuzz.positive, help="limit number of classes")
    parser.add_argument("--wait-ms", type=mqtt_fuzz.positive, default=30,
                        help="minimum delay per iteration to avoid exhausting local TCP ports")
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--resume", type=Path, help="resume a previously interrupted study")
    parser.add_argument("--no-confirm", action="store_true", help="skip the extra confirmation wave")
    parser.add_argument("--prepare-only", action="store_true")
    opts = parser.parse_args()
    seeds = ROOT / "seeds/mqtt"
    if not any(seeds.glob("*.raw")):
        raise RuntimeError(f"Missing MQTT seeds: {seeds}")
    sources = sorted((ARCHIVE / "Mutators").glob("*.cs"))
    owners = {name: source.name for source in sources for name in PATTERN.findall(source.read_text())}
    selected = [name for group in GROUPS for name, owner in sorted(owners.items()) if owner == group]
    if len(owners) != 115 or len(selected) != 38:
        raise RuntimeError(f"Unexpected archived class counts: {len(owners)}, {len(selected)}")
    if opts.limit:
        selected = selected[:opts.limit]
    if not opts.prepare_only:
        mqtt_fuzz.command(["docker", "info", "--format", "{{.ServerVersion}}"])
        mqtt_fuzz.command(["docker", "image", "inspect", "pdli/mosquitto:latest"])
    if opts.resume and (opts.output_dir or opts.limit or opts.prepare_only or opts.iterations):
        parser.error("--resume cannot be combined with --output-dir, --limit, --prepare-only or --iterations")
    output = (opts.resume or opts.output_dir or ROOT / "logs/mqtt" / (
        "legacy-class-study-" + datetime.now().strftime("%Y%m%d-%H%M%S"))).resolve()
    snapshot = output / "snapshot"
    inputs = [ARCHIVE / "datamodel.xml", DATA_ELEMENTS, COMPAT, *sources]
    hashes = {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in inputs}
    rows: list[dict[str, object]] = []
    coverage: dict[str, set[Branch]] = {}
    if opts.resume:
        metadata = json.loads((output / "config.json").read_text())
        if metadata["sources_sha256"] != hashes or metadata["selected"] != selected:
            raise RuntimeError("Input sources or selected classes changed since the study began")
        if metadata["seconds"] != opts.seconds or metadata["wait_ms"] != opts.wait_ms or metadata["iterations"] is not None:
            raise RuntimeError("Resume must use the original duration and wait time")
        rows = json.loads((output / "results.json").read_text())
        stored = json.loads((output / "branch_sets.json").read_text())
        coverage = {key: {tuple(item) for item in values} for key, values in stored.items()}
        # Preserve old logs; remove failed attempts from active results so the new
        # measurement replaces them without confusing the plotting code.
        failed_keys = {str(r["key"]) for r in rows if r["label"] == "control" and not r["valid"] or
                       len(r["selected"]) == 1 and not r["valid"]}
        rows = [r for r in rows if r["key"] not in failed_keys]
        coverage = {key: value for key, value in coverage.items() if key not in failed_keys}
    else:
        output.mkdir(parents=True, exist_ok=False)
        (snapshot / "plugins").mkdir(parents=True)
        adapted = snapshot / "adapted_sources"
        adapted.mkdir()
        staged_sources = []
        for source in sources:
            content = source.read_text().replace("Peach.LLM.Core.Dom.MqttVarInt", "Peach.LLM.Generated.Dom.MQTT.MqttVarInt")
            if "MqttVarInt" in content:
                content = "using Peach.LLM.Generated.Dom.MQTT;\n" + content
            target = adapted / source.name
            target.write_text(content)
            staged_sources.append(target)
        dll = snapshot / "plugins/MQTTLegacyMutators.dll"
        result = compile_csharp([*staged_sources, COMPAT], dll,
                                additional_references=[DATA_ELEMENTS], warnings_as_errors=False)
        (output / "build.log").write_text((result.stdout or "") + (result.stderr or ""))
        if result.returncode:
            raise RuntimeError(f"Legacy build failed: {output / 'build.log'}")
        for filename in ("Peach.LLM.dll", "Peach.LLM.Validations.Common.dll"):
            shutil.copy2(RUNTIME / filename, snapshot / "plugins" / filename)
        shutil.copy2(DATA_ELEMENTS, snapshot / "plugins/MQTTDataElements.dll")
        shutil.copy2(ARCHIVE / "datamodel.xml", snapshot / "datamodel.xml")
        metadata = {"seconds": opts.seconds, "iterations": opts.iterations, "classes": owners,
            "selected": selected, "sources_sha256": hashes,
            "seed": 123, "confirmation_seed": 456, "concurrency": 4, "wait_ms": opts.wait_ms,
            "method": "random control plus two-phase controls; exclude other legacy classes only; separate brokers"}
        (output / "config.json").write_text(json.dumps(metadata, indent=2) + "\n")
    print(f"Output: {output}", flush=True)

    def stage(wave: int, label: str, names: list[str], mode: str) -> mqtt_fuzz.Campaign:
        directory = output / f"wave-{wave:02d}" / label
        shutil.copytree(snapshot / "plugins", directory / "plugins")
        shutil.copy2(snapshot / "datamodel.xml", directory / "datamodel.xml")
        if mode == "random":
            (directory / "plugins/MQTTLegacyMutators.dll").unlink()
        mqtt_fuzz.write_pit(directory, seeds, mode, 3)
        tree = ET.parse(directory / "pit.xml")
        test = tree.getroot().find(f"{{{mqtt_fuzz.NS}}}Test")
        assert test is not None
        test.set("waitTime", str(opts.wait_ms / 1000))
        if mode == "llm":
            exclude = mqtt_fuzz.child(test, "Mutators", mode="exclude")
            for name in sorted(set(owners) - set(names)):
                mqtt_fuzz.child(exclude, "Mutator", **{"class": name})
        ET.indent(tree)
        tree.write(directory / "pit.xml", encoding="utf-8", xml_declaration=True)
        return mqtt_fuzz.Campaign(mode, directory)

    def run_wave(wave: int, jobs: list[tuple[str, list[str], str]], seed: int) -> None:
        campaigns = [stage(wave, *job) for job in jobs]
        (output / f"wave-{wave:02d}/plan.json").write_text(json.dumps({"seed": seed, "jobs": jobs}, indent=2) + "\n")
        print(f"Wave {wave}: " + ", ".join(j[0] for j in jobs), flush=True)
        if opts.prepare_only:
            return
        args = argparse.Namespace(peach_dir=RUNTIME, seed_dir=seeds, output_dir=output / f"wave-{wave:02d}",
            mode="both", host=None, port=None, llm_port=None, image="pdli/mosquitto:latest",
            iterations=opts.iterations, duration=f"{opts.seconds // 3600:02d}:{opts.seconds // 60 % 60:02d}:{opts.seconds % 60:02d}", seed=seed)
        status = mqtt_fuzz.run(args, campaigns)
        for campaign, (label, names, mode) in zip(campaigns, jobs):
            directory = campaign.directory
            metrics = mqtt_fuzz.log_metrics(campaign)
            counts: Counter[str] = Counter()
            same: Counter[str] = Counter()
            records: Counter[str] = Counter()
            if (directory / "console.log").exists():
                for line in (directory / "console.log").open(errors="replace"):
                    if line.startswith("[*] Mutator:"):
                        counts[line.split(":", 1)[1].strip()] += 1
                    elif line.startswith("[*] ***,"):
                        parts = line.rstrip("\n").split(",", 4)
                        if len(parts) == 5 and parts[2] in owners:
                            records[parts[2]] += 1
                            same[parts[2]] += parts[3] == parts[4]
            hit = branches(directory) if (directory / "coverage/final.info").exists() else set()
            key = f"{wave:02d}/{label}"
            coverage[key] = hit
            unexpected = {n for n in counts if n in owners} - set(names)
            generic = sum(v for n, v in counts.items() if n not in owners)
            valid = campaign.returncode == 0 and not metrics["test_error"] and bool(hit) and bool(generic) and not unexpected and not campaign.coverage_error
            row = {"key": key, "wave": wave, "seed": seed, "label": label, "mode": mode,
                "selected": names, "directory": str(directory), "valid": valid, "returncode": campaign.returncode,
                "coverage_error": campaign.coverage_error, "unexpected_classes": sorted(unexpected),
                "branches": len(hit), "generic_calls": generic, "legacy_calls": {n: counts[n] for n in names},
                "rendered_unchanged": {n: same[n] for n in names}, "rendered_records": {n: records[n] for n in names}, **metrics}
            rows.append(row)
            print(f"[{'P' if valid else 'N'}] {key}: {len(hit)} branches; "
                  f"legacy={sum(counts[n] for n in names)}, generic={generic}", flush=True)
        (output / "results.json").write_text(json.dumps(rows, indent=2) + "\n")
        (output / "branch_sets.json").write_text(json.dumps({k: sorted(v) for k, v in coverage.items()}) + "\n")
        if status == 130:
            raise KeyboardInterrupt

    if not opts.resume:
        run_wave(0, [("random", [], "random"), ("two-phase", [], "llm"),
                     ("selected-all", selected, "llm"), ("all115", sorted(owners), "llm")], 123)
    if not opts.prepare_only and not any(r["key"] == "00/random" and r["valid"] for r in rows):
        raise RuntimeError("Random baseline failed; refusing to run incomparable single-class tests")
    complete = {str(r["label"]) for r in rows if len(r["selected"]) == 1 and r["seed"] == 123 and r["valid"]}
    remaining = [name for name in selected if name not in complete]
    wave_start = max((int(p.name.removeprefix("wave-")) for p in output.glob("wave-*") if p.name.removeprefix("wave-").isdigit()), default=0) + 1
    for offset in range(0, len(remaining), 3):
        group = [(name, [name], "llm") for name in remaining[offset:offset + 3]]
        run_wave(wave_start + offset // 3, [("control", [], "llm"), *group], 123)
    if opts.prepare_only:
        return 0
    baseline_row = next(r for r in rows if r["key"] == "00/random" and r["valid"])
    baseline = coverage[str(baseline_row["key"])]
    singles = [r for r in rows if len(r["selected"]) == 1 and r["seed"] == 123 and r["valid"]]
    controls = {r["wave"]: r for r in rows if r["label"] == "control" and r["valid"]}
    for row in singles:
        row["new_vs_random"] = len(coverage[str(row["key"])] - baseline)
        control = controls.get(row["wave"])
        row["new_vs_same_phase"] = len(coverage[str(row["key"])] - coverage[str(control["key"])]) if control else None
    singles.sort(key=lambda r: (int(r["new_vs_random"]), int(r["new_vs_same_phase"] or 0)), reverse=True)
    (output / "ranking.json").write_text(json.dumps(singles, indent=2) + "\n")
    if len(singles) >= 3 and not opts.iterations and not opts.no_confirm:
        top3 = [str(row["label"]) for row in singles[:3]]
        run_wave(wave_start + (len(remaining) + 2) // 3, [("random", [], "random"), ("control", [], "llm"),
                 ("top3", top3, "llm"), ("selected-all", selected, "llm")], 456)
    print(f"Completed: {output}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
