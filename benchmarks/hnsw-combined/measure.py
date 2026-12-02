#!/usr/bin/env python3
"""Measure end-to-end HNSW insertion in four period-balanced blocks of independent JVMs."""
import argparse
import csv
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
from statistics import median
import subprocess

HERE = Path(__file__).resolve().parent
VARIANTS = ["upstream", "snapshot", "grouped", "combined"]


def digest(path):
    with path.open("rb") as data:
        return sha256(data.read()).hexdigest()


def run(args):
    out = args.result_dir.resolve()
    out.mkdir(parents=True, exist_ok=False)
    build = args.build_dir.resolve()
    corpus = args.vectors.resolve()
    jars = sorted(path for path in (build / "jars").glob("*.jar") if "-sources" not in path.name)
    library = os.pathsep.join(map(str, jars))
    driver = out / "driver"
    driver.mkdir()
    java = str(args.java_home.resolve() / "bin/java")
    javac = str(args.java_home.resolve() / "bin/javac")
    version = subprocess.check_output([java, "-version"], text=True, stderr=subprocess.STDOUT)
    subprocess.run([javac, "--release", "21", "-cp", library, "-d", str(driver),
                    str(HERE.parent / "hnsw/java/HnswBenchmark.java"), str(HERE / "WholeInsertTrial.java")], check=True)
    base = out / "base.index"

    def execute(variant, setup, log):
        cp = os.pathsep.join([str(driver), str(build / variant), library])
        flag = "write" if setup else "read"
        cmd = [java, "-Xms256m", "-Xmx768m", "-XX:ActiveProcessorCount=4", "-cp", cp,
               f"-Dhnsw.base.{flag}={base}", f"-Dhnsw.group.size={args.batch}", "WholeInsertTrial",
               str(corpus), str(args.updates), "4", args.order, str(args.warmups), str(args.repeats)]
        result = subprocess.run(cmd, capture_output=True, text=True)
        log.write_text(result.stdout + result.stderr)
        if result.returncode:
            raise RuntimeError(f"{variant} failed; see {log}\n{result.stderr[-600:]}")
        return list(csv.DictReader(result.stdout.splitlines()))

    if args.base:
        shutil.copyfile(args.base, base)
    else:
        execute("upstream", True, out / "seed.log")
    # Williams square balances position and ordered first-order carryover; an ABBA/BAAB
    # control supplies the inexpensive comparison for the shuffled 20-paper workload.
    if args.two_arms:
        orders = [["upstream", "combined"], ["combined", "upstream"]] * 2
    else:
        orders = [[VARIANTS[(offset + i) % 4] for i in (0, 1, 3, 2)] for offset in range(4)]
    orders *= args.cycles
    info = dict(java=version.splitlines()[0], vectors_sha256=digest(corpus), base_sha256=digest(base),
                order=args.order, updates=args.updates, workers=4, group_size=args.batch,
                warmups_per_fork=args.warmups, measured_per_fork=args.repeats, fork_orders=orders,
                timing="entire synchronous addAll; snapshot load, held-out recall, and graph inspection excluded")
    (out / "settings.json").write_text(json.dumps(info, indent=2) + "\n")
    with (out / "trials.csv").open("w", newline="") as file:
        writer = None
        for block, order in enumerate(orders, 1):
            for position, variant in enumerate(order, 1):
                rows = execute(variant, False, out / f"{block}-{position}-{variant}.log")
                if len(rows) != args.repeats:
                    raise RuntimeError("Incomplete measurement")
                if writer is None:
                    writer = csv.DictWriter(file, ["block", "position", "variant", *rows[0]], lineterminator="\n")
                    writer.writeheader()
                writer.writerows(dict(row, block=block, position=position, variant=variant) for row in rows)
                file.flush()
                print(f"{block}/{position} {variant}: {median(float(r['insert_ms']) for r in rows):.2f} ms", flush=True)
    with (out / "trials.csv").open() as file:
        rows = list(csv.DictReader(file))
    with (out / "paired.csv").open("w", newline="") as file:
        writer = csv.writer(file, lineterminator="\n")
        writer.writerow(["block", "variant", "median_ms", "baseline_median_ms", "saved_ms", "time_reduction_pct"])
        for block, order in enumerate(orders, 1):
            groups = {v: median(float(r["insert_ms"]) for r in rows if r["variant"] == v and int(r["block"]) == block)
                      for v in order}
            before = groups["upstream"]
            for variant, ms in groups.items():
                writer.writerow([block, variant, f"{ms:.4f}", f"{before:.4f}", f"{before-ms:.4f}",
                                 f"{100 * (before-ms)/before:.3f}"])


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("vectors", type=Path)
    p.add_argument("build_dir", type=Path, help="Output directory of prepare.py")
    p.add_argument("result_dir", type=Path, help="New result directory")
    p.add_argument("--java-home", required=True, type=Path)
    p.add_argument("--base", type=Path, help="Optional locally generated trusted base snapshot with identical split")
    p.add_argument("--updates", type=int, required=True)
    p.add_argument("--order", choices=["paper", "shuffled", "presplit"], required=True)
    p.add_argument("--warmups", type=int, default=4)
    p.add_argument("--repeats", type=int, default=5)
    p.add_argument("--batch", type=int, default=64)
    p.add_argument("--two-arms", action="store_true", help="Measure upstream and combined only")
    p.add_argument("--cycles", type=int, choices=(1, 2), default=1, help="Full four-block order cycles")
    run(p.parse_args())
