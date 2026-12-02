#!/usr/bin/env python3
"""Publish comparable fork medians and trial data from one or more complete same-snapshot runs."""
import argparse
import csv
import json
from pathlib import Path
from statistics import median


def read_csv(path):
    with path.open() as stream:
        return list(csv.DictReader(stream))


def write_csv(path, records):
    with path.open("x", newline="") as stream:
        writer = csv.DictWriter(stream, list(records[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(records)


def collect(directories, prefix):
    trials, pairs, settings = [], [], None
    block_offset = 0
    order = []
    for d in directories:
        info = json.loads((d / "settings.json").read_text())
        new_order = info.pop("fork_orders")
        if settings and info != settings:
            raise ValueError("Cannot combine runs with different inputs, snapshots, or JVM settings")
        settings = info
        order.extend(new_order)
        for name, dest in (("paired.csv", pairs), ("trials.csv", trials)):
            rows = read_csv(d / name)
            expected = sum(map(len, new_order)) * (1 if name == "paired.csv" else info["measured_per_fork"])
            if len(rows) != expected:
                raise ValueError(f"Incomplete {d / name}")
            for row in rows:
                row["block"] = int(row["block"]) + block_offset
                dest.append(row)
        block_offset += len(new_order)
    prefix.parent.mkdir(parents=True, exist_ok=True)
    def report(suffix): return prefix.parent / (prefix.name + suffix)
    write_csv(report("-trials.csv"), trials)
    write_csv(report("-paired.csv"), pairs)
    with report("-settings.json").open("x") as f:
        json.dump(dict(settings, fork_orders=order), f, indent=2)
        f.write("\n")
    for variant in sorted({r["variant"] for r in pairs}):
        pv = [r for r in pairs if r["variant"] == variant]
        tv = [r for r in trials if r["variant"] == variant]
        def values(col, data): return [float(r[col]) for r in data]
        reductions = values("time_reduction_pct", pv)
        recalls = values("recall_at_10", tv)
        print(variant, json.dumps({
            "forks": len(pv), "trials": len(tv), "median_fork_ms": round(median(values("median_ms", pv)), 3),
            "median_within_block_saved_ms": round(median(values("saved_ms", pv)), 3),
            "median_within_block_reduction_pct": round(median(reductions), 3),
            "minmax_reduction_pct": [min(reductions), max(reductions)],
            "blocks_faster": sum(r > 0 for r in reductions), "recall_at10_range": [min(recalls), max(recalls)],
            "worst_self_hits": int(min(values("new_self_hits", tv))), "min_reachable_l0": int(min(values("reachable_l0", tv))),
            "min_reachable_new_l0": int(min(values("reachable_new_l0", tv)))}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("prefix", type=Path, help="Fresh output prefix for published CSV and settings")
    parser.add_argument("directories", nargs="+", type=Path)
    args = parser.parse_args()
    collect(args.directories, args.prefix)
