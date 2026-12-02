"""Submit local shards and measure the wall time until every job is observed complete."""
import argparse
import json
from pathlib import Path
import time

from bench_service import track_ingest


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", default="http://127.0.0.1:8080")
    parser.add_argument("--corpus-root", type=Path, required=True, help="same shard root as the service")
    parser.add_argument("--shard", action="append", required=True)
    parser.add_argument("--timeout", type=float, default=45)
    parser.add_argument("--job-timeout", type=float, default=3600)
    parser.add_argument("--out", type=Path, required=True, help="new JSON file")
    args = parser.parse_args()
    if len(set(args.shard)) != len(args.shard) or min(args.timeout, args.job_timeout) <= 0:
        parser.error("Use distinct shards and positive timeouts")
    if any(Path(shard).name != shard or shard in (".", "..") for shard in args.shard):
        parser.error("Use shard names from the corpus root")
    papers = set()
    for shard in args.shard:
        manifest = args.corpus_root / shard / "manifest.txt"
        papers.update(key.strip() for key in manifest.read_text().splitlines() if key.strip())
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open("x") as report:
        start = time.monotonic()
        jobs = track_ingest(args, start)
        elapsed = time.monotonic() - start
        completed = all(job["status"] == "COMPLETED" for job in jobs)
        result = dict(manifestVersions=len(papers), elapsedSeconds=elapsed, jobs=jobs, completed=completed)
        json.dump(result, report, indent=2)
        report.write("\n")
    print(f"{len(papers)} input versions, {elapsed:.3f}s, completed={completed}")
    raise SystemExit(0 if completed else 1)
