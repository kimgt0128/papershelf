#!/usr/bin/env python3
"""Run full HNSW insertion on matched baseline graphs in fresh, counterbalanced JVM forks."""
import argparse
import csv
import os
from pathlib import Path
import re
import subprocess

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('vectors', type=Path)
parser.add_argument('build_dir', type=Path, help='output of prepare.py')
parser.add_argument('result_dir', type=Path, help='new directory')
parser.add_argument('--repeats', type=int, default=3)
args = parser.parse_args()
build = args.build_dir.resolve()
out = args.result_dir.resolve()
out.mkdir(parents=True, exist_ok=False)
sequence = ['upstream', 'snapshot', 'snapshot', 'upstream']
base = out / 'base.index'
deps = sorted(p for p in (build / 'jars').glob('*.jar') if '-sources' not in p.name)
# Seed in a separate JVM so no measured fork receives thousands of extra insertions as JIT warm-up.
upstream_cp = os.pathsep.join(map(str, [build / 'upstream', build / 'driver', *deps]))
with (out / 'seed.log').open('w') as log:
    subprocess.run(['java', '-cp', upstream_cp, f'-Dhnsw.base.write={base}', 'HnswBenchmark',
                    str(args.vectors.resolve()), '1', '1'], stdout=log, stderr=log, check=True)
with (out / 'trials.csv').open('w', newline='') as times, (out / 'jfr.csv').open('w', newline='') as events:
    latency = csv.writer(times, lineterminator='\n')
    monitors = csv.writer(events, lineterminator='\n')
    monitors.writerow(['fork_order', 'variant', 'workers', 'node_enter_events', 'wait_ms', 'searchBaseLayer_events'])
    for profile in [False, True]:
        for fork, variant in enumerate(sequence, 1):
            cp = os.pathsep.join(map(str, [build / variant, build / 'driver', *deps]))
            cmd = ['java', '-cp', cp, f'-Dhnsw.base.read={base}']
            if profile:
                cmd.append(f'-Dhnsw.jfr={out}/{fork}-{variant}.jfr')
            cmd += ['HnswBenchmark', str(args.vectors.resolve()), '1' if profile else str(args.repeats),
                    '4' if profile else '1,2,4']
            run = subprocess.run(cmd, capture_output=True, text=True)
            log = out / f'{"jfr" if profile else "timing"}-{fork}-{variant}.log'
            log.write_text(run.stdout + run.stderr)
            if run.returncode:
                raise SystemExit(f'Fork failed. See {log}')
            if profile:
                total = re.search(r'blocked enters=(\d+), cumulative wait=([\d.]+)ms', run.stderr)
                if not total:
                    raise ValueError(f'Missing node monitor summary in {log}')
                sites = re.findall(r'node entry site=searchBaseLayer:\d+ events=(\d+)', run.stderr)
                monitors.writerow([fork, variant, 4, *total.groups(), sum(map(int, sites))])
                events.flush()
            else:
                rows = list(csv.reader(run.stdout.splitlines()))
                if len(rows) != 3 * args.repeats + 1 or not rows[0] or rows[0][0] != 'rep':
                    raise ValueError(f'Unexpected trial output in {log}')
                if fork == 1:
                    latency.writerow(['fork_order', 'variant', *rows[0]])
                latency.writerows([fork, variant, *row] for row in rows[1:])
                times.flush()
