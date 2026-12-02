"""Measure PaperShelf HTTP searches at a fixed arrival rate, optionally during shard ingestion.

For an A/B comparison, start from the same published corpus and run identical settings
with and without --shard. Use new paper versions in the ingest shards; already-indexed
versions are skipped by the service. Repeat separately for --index EXACT and HNSW.

Latency starts at each request's scheduled arrival, so client backlog is included.
Percentiles use successful responses; errors and timeouts have separate counts.
Overlap counts dispatched requests that intersect observed PROCESSING intervals
(polling can miss short jobs). The trace and summary are saved under --out.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from itertools import count
import json
import math
from pathlib import Path
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from uuid import uuid4

from evaluate import score


def api(base, path, timeout, body=None):
    data = None if body is None else json.dumps(body).encode()
    request = Request(base.rstrip("/") + path, data=data, headers={"Content-Type": "application/json"})
    with urlopen(request, timeout=timeout) as response:
        return json.load(response)


def latency_summary(values):
    values = sorted(values)
    if not values:
        return None
    return {f"p{p}": round(values[math.ceil(len(values) * p / 100) - 1], 3) for p in (50, 95, 99)}


def search_stream(args, items, sequence, start):
    rows = []
    for seq in sequence:
        if seq >= args.requests:
            break
        due = start + seq / args.qps
        time.sleep(max(0, due - time.monotonic()))
        sent = time.monotonic()
        row = {"seq": seq, "questionIndex": seq % len(items),
               "scheduledS": due - start, "startS": sent - start, "dispatched": False}
        item = items[row["questionIndex"]]
        payload = {"question": item["question"], "mode": args.mode, "index": args.index}
        if not args.global_search and item.get("paperId"):
            payload.update(paperId=item["paperId"], version=item["version"])
        try:
            remaining = args.timeout - (sent - due)
            if remaining <= 0:
                row["error"] = "timeout_before_dispatch"
            else:
                row["dispatched"] = True
                result = api(args.base, "/search", remaining, payload)
                done = time.monotonic()
                row["endS"] = done - start
                row["exactFallback"] = result["exactFallback"]
                row["serverMs"] = result["elapsedMs"]
                if item.get("evidence"):
                    row["evidenceRecallAt5"] = score(result["hits"], item)[0]
                if done - due > args.timeout:
                    row["error"] = "timeout"
        except TimeoutError:
            row["error"] = "timeout"
        except HTTPError as error:
            row["error"] = f"http_{error.code}"
        except URLError as error:
            row["error"] = "timeout" if isinstance(error.reason, TimeoutError) else str(error.reason)
        except (ValueError, KeyError, OSError) as error:
            row["error"] = str(error)
        row.setdefault("endS", time.monotonic() - start)
        row["latencyMs"] = (row["endS"] - row["scheduledS"]) * 1000
        rows.append(row)
    return rows


def track_ingest(args, start):
    jobs = []
    run_id = str(uuid4())
    for shard in args.shard:
        job = {"shard": shard, "runId": run_id, "submitS": time.monotonic() - start}
        jobs.append(job)
        try:
            result = api(args.base, "/ingest", args.timeout, {"runId": run_id, "shardId": shard})
            job.update(jobId=result["jobId"], status=result["status"])
        except (OSError, ValueError, KeyError) as error:
            job.update(status="SUBMIT_ERROR", error=str(error), endS=time.monotonic() - start)
    pending = [j for j in jobs if "jobId" in j]
    deadline = start + args.job_timeout
    while pending:
        for job in pending.copy():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                job["status"] = "WAIT_TIMEOUT"
            else:
                try:
                    result = api(args.base, "/jobs/" + job["jobId"], min(args.timeout, remaining))
                    observed = time.monotonic() - start
                    job["status"] = result["status"]
                    if job["status"] == "PROCESSING":
                        job.setdefault("firstProcessingS", observed)
                        job["lastProcessingS"] = observed
                    if job["status"] in ("QUEUED", "PROCESSING"):
                        continue
                    if result.get("failedStage"):
                        job["failedStage"] = result["failedStage"]
                except (OSError, ValueError, KeyError) as error:
                    job["pollErrors"] = job.get("pollErrors", 0) + 1
                    job["lastPollError"] = str(error)
                    if isinstance(error, URLError) and (
                            not isinstance(error, HTTPError) or error.code >= 500):
                        continue
                    if isinstance(error, TimeoutError):
                        continue
                    job["status"] = "POLL_ERROR"
            job["endS"] = time.monotonic() - start
            pending.remove(job)
        if pending:
            time.sleep(0.2)
    return jobs


def benchmark(args):
    query_bytes = args.queries.read_bytes()
    raw = json.loads(query_bytes)
    if not isinstance(raw, list) or not raw:
        raise ValueError("Queries must be a non-empty JSON array")
    items = [{"question": item} if isinstance(item, str) else item for item in raw]
    for item in items:
        if not item.get("question") or bool(item.get("paperId")) != bool(item.get("version")):
            raise ValueError("Each item needs a question and either both paperId/version or neither")
        if item.get("evidence") and not item.get("paperId"):
            raise ValueError("Gold evidence must identify its paperId and version")
    args.out.mkdir(parents=True, exist_ok=False)
    sequence = count()
    start = time.monotonic()
    with ThreadPoolExecutor(max_workers=args.clients + 1) as pool:
        tracking = pool.submit(track_ingest, args, start)
        clients = [pool.submit(search_stream, args, items, sequence, start) for _ in range(args.clients)]
        rows = sorted((row for client in clients for row in client.result()), key=lambda row: row["seq"])
        jobs = tracking.result()
    ok = [row for row in rows if "error" not in row]
    search_seconds = max(row["endS"] for row in rows)
    recalls = [row["evidenceRecallAt5"] for row in ok if "evidenceRecallAt5" in row]
    observed = [(j["firstProcessingS"], j["lastProcessingS"]) for j in jobs if "firstProcessingS" in j]
    for row in rows:
        row["overlapsObservedProcessing"] = row["dispatched"] and any(
            row["startS"] <= end and row["endS"] >= begin for begin, end in observed)
    summary = {"workload": "mixed" if jobs else "search-only", "mode": args.mode, "index": args.index,
               "queryCount": len(items), "queryFileSha256": sha256(query_bytes).hexdigest(),
               "globalSearch": args.global_search, "timeoutSeconds": args.timeout,
               "targetQps": args.qps, "clients": args.clients, "requests": len(rows), "successful": len(ok),
               "errors": sum("error" in row and not row["error"].startswith("timeout") for row in rows),
               "timeouts": sum(row.get("error", "").startswith("timeout") for row in rows),
               "successfulQps": len(ok) / search_seconds,
               "successfulLatencyMs": latency_summary(r["latencyMs"] for r in ok),
               "dispatchDelayMs": latency_summary(1000 * (r["startS"] - r["scheduledS"]) for r in rows),
               "exactFallbacks": sum(r["exactFallback"] for r in ok),
               "evidenceRecallAt5": sum(recalls) / len(recalls) if recalls else None,
               "requestsOverlappingObservedProcessing": sum(r["overlapsObservedProcessing"] for r in rows),
               "overlappingSuccessfulLatencyMs": latency_summary(
                   r["latencyMs"] for r in ok if r["overlapsObservedProcessing"]),
               "searchSeconds": search_seconds, "jobs": jobs}
    (args.out / "queries.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    (args.out / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    print(json.dumps(summary, indent=2))
    return 0 if len(ok) == len(rows) and all(j["status"] == "COMPLETED" for j in jobs) else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--base", default="http://localhost:8080")
    parser.add_argument("--queries", type=Path, default=Path("evaluation/demo.json"),
                        help="JSON array of question strings or objects as in evaluation/demo.json")
    parser.add_argument("--global-search", action="store_true", help="search across papers; keep gold version for scoring")
    parser.add_argument("--shard", action="append", default=[], help="new ingest shard; repeat once per shard")
    parser.add_argument("--requests", type=int, default=100)
    parser.add_argument("--qps", type=float, default=10)
    parser.add_argument("--clients", type=int, default=4)
    parser.add_argument("--timeout", type=float, default=30, help="request budget from scheduled arrival, seconds")
    parser.add_argument("--job-timeout", type=float, default=600, help="maximum time to observe ingest completion, seconds")
    parser.add_argument("--mode", choices=("VECTOR", "HYBRID"), default="VECTOR")
    parser.add_argument("--index", choices=("EXACT", "HNSW"), default="EXACT")
    parser.add_argument("--out", type=Path, required=True, help="new output directory for JSONL and summary")
    args = parser.parse_args()
    if any(v <= 0 or not math.isfinite(v) for v in (args.requests, args.qps, args.clients, args.timeout, args.job_timeout)):
        parser.error("Requests, qps, clients and timeouts must be positive and finite")
    if len(set(args.shard)) != len(args.shard):
        parser.error("Each --shard must be distinct")
    raise SystemExit(benchmark(args))
