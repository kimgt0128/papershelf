"""Measure HTTP ingestion on fixed paper shards using an isolated local PostgreSQL."""
import argparse
import csv
from datetime import datetime
import hashlib
import json
import math
import os
from pathlib import Path
import re
import signal
import statistics
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
from bench_service import api, track_ingest

CONTAINER = os.environ.get("PAPERSHELF_BENCH_CONTAINER", "papershelf-thread-bench-300-20261202")
BASE = "http://127.0.0.1:28092"
SERVICE_JAR = Path(os.environ.get("PAPERSHELF_BENCH_JAR", ROOT / "build/libs/papershelf-0.0.1-SNAPSHOT.jar"))
FIELDS = ["repeat", "workers", "elapsedSeconds", "completed", "papers", "paragraphs", "vectors", "distinctKeys",
          "embeddingSumMs", "jdbcSumMs", "indexSumMs", "indexThreads", "maxOverlappingIndexCalls",
          "cpuMeanPercent", "cpuPeakPercent", "rssPeakMiB", "pollErrors", "vectorsChecksum", "log"]


def command(arguments, **kwargs):
    return subprocess.check_output(arguments, text=True, **kwargs).strip()


def sql(query):
    return command(["docker", "exec", CONTAINER, "psql", "-U", "papershelf", "-d", "papershelf", "-XAtc", query])


def verify_benchmark_db(expected_label, expected_port):
    label = command(["docker", "inspect", CONTAINER, "--format", '{{index .Config.Labels "papershelf.task"}}'])
    binding = command(["docker", "port", CONTAINER, "5432/tcp"])
    if label != expected_label or binding != f"127.0.0.1:{expected_port}":
        raise RuntimeError("The target container is not this task's benchmark DB")


def clear_benchmark_rows(expected_label="thread-benchmark", expected_port=25434):
    verify_benchmark_db(expected_label, expected_port)
    if sql("SELECT to_regclass('public.passages')"):
        tables = ["passages", "paper_paragraphs", "paper_versions", "ingest_jobs"]
        if sql("SELECT to_regclass('public.ingest_paper_tickets')"):
            tables.append("ingest_paper_tickets")
        sql("TRUNCATE " + ", ".join(tables))


def counts():
    return json.loads(sql("""
        SELECT json_build_object(
          'papers', (SELECT count(*) FROM paper_versions),
          'paragraphs', (SELECT count(*) FROM paper_paragraphs),
          'vectors', (SELECT count(*) FROM passages),
          'distinctKeys', (SELECT count(DISTINCT (paper_id,version,paragraph_id,start_offset)) FROM passages),
          'vectorsChecksum', (SELECT md5(string_agg(md5(paper_id||':'||version||':'||paragraph_id||':'||start_offset||':'||embedding::text),
                '' ORDER BY paper_id,version,paragraph_id,start_offset)) FROM passages),
          'profile', (SELECT profile FROM passage_index_profile WHERE singleton))
    """))


def start_service(workers, shards, log, java_home, db_trace):
    environment = os.environ.copy()
    process = subprocess.Popen([
        str(java_home / "bin/java"), "-Xms512m", "-Xmx4g", "-jar", str(SERVICE_JAR),
        "--server.address=127.0.0.1", "--server.port=28092",
        "--spring.datasource.url=jdbc:postgresql://127.0.0.1:25434/papershelf?ApplicationName=papershelf-bench",
        *(["--logging.level.papershelf.diagnostics.jdbc=DEBUG"] if db_trace else []),
        "--papershelf.worker-count=" + str(workers), "--papershelf.poll-ms=100",
        "--papershelf.corpus-root=" + str(shards), "--papershelf.chunk.max-tokens=256",
        "--papershelf.chunk.overlap-tokens=64", "--papershelf.chunk.strategy=WINDOW",
        "--papershelf.embedding-dimensions=384", "--papershelf.embedding-batch-size=16",
        "--papershelf.embedding-window-batches=4", "--management.endpoints.web.exposure.include=health,metrics"
    ], cwd=ROOT, env=environment, stdout=log, stderr=subprocess.STDOUT)
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError("Service exited during startup, see " + log.name)
        try:
            if api(BASE, "/actuator/health", 2).get("status") == "UP":
                return process
        except (OSError, ValueError):
            pass
        time.sleep(.25)
    process.terminate()
    raise TimeoutError("Service did not become ready")


def stop_service(process):
    if process.poll() is None:
        process.send_signal(signal.SIGTERM)
        try:
            process.wait(timeout=30)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


def database_activity():
    # Do not persist SQL (it may contain source text or vectors). Idle-in-transaction
    # backends can hold a connection during inference without executing an INSERT.
    return json.loads(sql("""
        SELECT coalesce(json_agg(s), '[]') FROM (
          SELECT state, wait_event_type, wait_event,
                 CASE WHEN state <> 'active' THEN 'idle'
                      WHEN ltrim(query) ILIKE 'INSERT INTO passages %' THEN 'passage_insert'
                      WHEN ltrim(query) ILIKE 'COMMIT%' THEN 'commit'
                      ELSE 'other' END AS operation,
                 count(*) AS sessions
          FROM pg_stat_activity
          WHERE datname = current_database() AND application_name = 'papershelf-bench'
                AND pid <> pg_backend_pid()
          GROUP BY 1, 2, 3, 4 ORDER BY 1, 2, 3, 4
        ) s
    """))


def process_cpu_seconds(pids):
    if not pids:
        return {}
    lines = command(["ps", "-p", ",".join(pids), "-o", "pid=,time="]).splitlines()
    totals = {}
    for line in lines:
        pid, clock = line.split()
        seconds = 0.0
        for part in clock.split(":"):
            seconds = 60 * seconds + float(part)
        totals[pid] = seconds
    if set(totals) != set(pids):
        raise RuntimeError("A measured JVM exited before CPU accounting finished")
    return totals


def sample_resources(process, stopped, samples, diagnostic, db_trace):
    while not stopped.wait(1):
        try:
            values = command(["ps", "-p", str(process.pid), "-o", "%cpu=,rss="]).split()
            sample = dict(time=time.time(), cpuPercent=float(values[0]), rssKiB=int(values[1]))
            if diagnostic or db_trace or len(samples) % 5 == 0:
                for metric in ["hikaricp.connections.active", "hikaricp.connections.pending", "jvm.threads.live"]:
                    reading = api(BASE, "/actuator/metrics/" + metric, 3)
                    sample[metric] = reading["measurements"][0]["value"]
                if db_trace:
                    try:
                        sample["pgActivity"] = database_activity()
                    except (ValueError, subprocess.SubprocessError) as exc:
                        sample["pgActivityError"] = type(exc).__name__
                else:
                    sample["pgWaits"] = sql("SELECT coalesce(wait_event_type,'running'),count(*) FROM pg_stat_activity WHERE datname='papershelf' AND state='active' AND pid<>pg_backend_pid() GROUP BY 1")
            samples.append(sample)
        except (OSError, ValueError, IndexError, KeyError, subprocess.SubprocessError):
            pass


def jdbc_intervals(batches, papers):
    # Both endpoints are from System.nanoTime() in the same service JVM.
    # Count overlapping calls once for the union and individually for the sum.
    intervals = sorted((row["start_ns"], row["end_ns"]) for row in batches)
    if not intervals or any(end < start for start, end in intervals):
        raise ValueError("Missing or invalid JDBC intervals")
    durations = sorted(end - start for start, end in intervals)
    union = 0
    previous_end = intervals[0][0]
    for start, end in intervals:
        union += max(0, end - max(start, previous_end))
        previous_end = max(previous_end, end)
    if (sum(row["batch_rows"] for row in batches) != sum(row["chunks"] for row in papers)
            or len(batches) != sum(math.ceil(row["chunks"] / row["batch_size"]) for row in papers)
            or not math.isclose(sum(durations) / 1e6, sum(row["jdbc_batch_ms"] for row in papers),
                                abs_tol=1e-5)):
        raise ValueError("JDBC trace does not cover the measured paper totals")
    return dict(batches=len(batches), sumMs=sum(durations) / 1e6, unionMs=union / 1e6,
                p50Ms=statistics.median(durations) / 1e6, p95Ms=durations[math.ceil(.95 * len(batches)) - 1] / 1e6)


def log_metrics(path, offset, db_trace):
    rows = []
    with path.open() as stream:
        stream.seek(offset)
        for line in stream:
            try:
                rows.append(json.loads(line))
            except ValueError:
                pass
    papers = [row for row in rows if row.get("message") == "paper.index.batches"]
    indexes = [row for row in rows if row.get("message") == "stage.completed" and row.get("stage") == "index"]
    events = []
    for row in indexes:
        timestamp = re.sub(r"\.(\d+)(?=[+-]|Z)", lambda match: "." + (match.group(1) + "000000")[:6], row["@timestamp"])
        finish = datetime.fromisoformat(timestamp).timestamp()
        events.extend([(finish - row["elapsed_ms"] / 1000, 1), (finish, -1)])
    active = maximum = 0
    for _, change in sorted(events):
        active += change
        maximum = max(maximum, active)
    trace = {}
    if db_trace:
        batches = [row for row in rows if row.get("message") == "passage.jdbc.batch"]
        trace["jdbcIntervals"] = jdbc_intervals(batches, papers)
    return dict(**trace, embeddingSumMs=sum(row["embedding_ms"] for row in papers),
                jdbcSumMs=sum(row["jdbc_batch_ms"] for row in papers),
                indexSumMs=sum(row["elapsed_ms"] for row in indexes),
                indexThreads=len({row["thread_name"] for row in indexes}),
                maxOverlappingIndexCalls=maximum,
                indexedPapers=len(papers), indexedChunks=sum(row["chunks"] for row in papers))


def trial(workers, repeat, out, shards, paper_count, java_home, diagnostic=False, db_trace=False):
    name = ("profile" if diagnostic else "r" + str(repeat)) + "-w" + str(workers)
    path = out / (name + ".log")
    clear_benchmark_rows()
    with path.open("x") as log:
        process = start_service(workers, shards, log, java_home, db_trace)
        try:
            args = SimpleNamespace(base=BASE, timeout=30, job_timeout=7200, shard=["warmup"])
            warmup = track_ingest(args, time.monotonic())
            if not all(job["status"] == "COMPLETED" for job in warmup):
                raise RuntimeError("Warm-up failed: " + json.dumps(warmup))
            clear_benchmark_rows()
            empty = counts()
            if empty["vectors"] != 0 or empty["papers"] != 0:
                raise RuntimeError("Benchmark database is not empty")
            if diagnostic:
                command([str(java_home / "bin/jcmd"), str(process.pid), "JFR.start", "name=scaling", "settings=profile",
                         "filename=" + str(out / (name + ".jfr"))])
            offset = path.stat().st_size
            samples = []
            stopped = threading.Event()
            sampler = threading.Thread(target=sample_resources, args=(process, stopped, samples, diagnostic, db_trace), daemon=True)
            sampler.start()
            args.shard = sorted(path.name for path in shards.iterdir() if path.is_dir() and path.name.startswith("pilot-"))
            model_pids = re.findall(r"^MINILM_READY slot=\d+ pid=(\d+)$", path.read_text(), re.M)
            if os.environ.get("MINILM_BENCH_CHILD_CLASSPATH") and len(set(model_pids)) != workers:
                raise RuntimeError("Expected one distinct MiniLM process per worker")
            observed_pids = [str(process.pid), *model_pids] if model_pids else []
            cpu_start = process_cpu_seconds(observed_pids)
            start = time.monotonic()
            try:
                jobs = track_ingest(args, start)
                elapsed = time.monotonic() - start
                cpu_end = process_cpu_seconds(observed_pids)
            finally:
                stopped.set()
                sampler.join(timeout=8)
            if diagnostic:
                command([str(java_home / "bin/jcmd"), str(process.pid), "JFR.stop", "name=scaling"])
                (out / (name + "-threads.txt")).write_text(command([str(java_home / "bin/jcmd"), str(process.pid), "Thread.print"]))
            snapshot = counts()
            result = dict(repeat=repeat, workers=workers, elapsedSeconds=elapsed,
                          completed=all(job["status"] == "COMPLETED" for job in jobs),
                          jobs=jobs, **snapshot, log=str(path), resourceSamples=samples,
                          pollErrors=sum(job.get("pollErrors", 0) for job in jobs))
            if model_pids:
                result.update(modelPids=model_pids, servicePid=process.pid,
                              processCpuSeconds={pid: round(cpu_end[pid] - cpu_start[pid], 3) for pid in observed_pids})
            result.update(cpuMeanPercent=statistics.mean(sample["cpuPercent"] for sample in samples) if samples else None,
                          cpuPeakPercent=max((sample["cpuPercent"] for sample in samples), default=None),
                          rssPeakMiB=max((sample["rssKiB"] / 1024 for sample in samples), default=None))
        finally:
            stop_service(process)
    (out / (name + ".json")).write_text(json.dumps(result, indent=2) + "\n")
    result.update(log_metrics(path, offset, db_trace))
    (out / (name + ".json")).write_text(json.dumps(result, indent=2) + "\n")
    valid = result["completed"] and result["papers"] == paper_count and result["vectors"] == result["distinctKeys"] == result["indexedChunks"]
    valid = valid and result["indexedPapers"] == paper_count and result["pollErrors"] == 0
    if not valid:
        raise RuntimeError("Incomplete work, see " + str(out / (name + ".json")))
    return result


def write_summary(out, results):
    summary = []
    for workers in sorted({row["workers"] for row in results}):
        group = [row for row in results if row["workers"] == workers]
        times = [row["elapsedSeconds"] for row in group]
        summary.append(dict(workers=workers, runs=len(group), medianSeconds=statistics.median(times),
                            minSeconds=min(times), maxSeconds=max(times),
                            meanCpuPercent=statistics.mean(row["cpuMeanPercent"] for row in group),
                            medianEmbeddingSumMs=statistics.median(row["embeddingSumMs"] for row in group),
                            medianJdbcSumMs=statistics.median(row["jdbcSumMs"] for row in group),
                            maxObservedIndexOverlap=max(row["maxOverlappingIndexCalls"] for row in group),
                            vectorCounts=sorted({row["vectors"] for row in group}),
                            checksums=sorted({row["vectorsChecksum"] for row in group})))
    (out / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--corpus", type=Path, required=True)
    parser.add_argument("--shards-root", type=Path, required=True)
    parser.add_argument("--java-home", type=Path, default=os.environ.get("JAVA_HOME"))
    parser.add_argument("--workers", default="1,2,4,8,16")
    parser.add_argument("--repeats", type=int, default=1)
    parser.add_argument("--profile", action="store_true")
    parser.add_argument("--db-trace", action="store_true", help="Log JDBC batch intervals and sample PostgreSQL sessions")
    args = parser.parse_args()
    if args.java_home is None or not (args.java_home / "bin/java").is_file():
        parser.error("Supply a JDK with --java-home or JAVA_HOME")
    args.out = args.out.resolve()
    args.out.mkdir(parents=True, exist_ok=False)
    workers = [int(value) for value in args.workers.split(",")]
    if args.repeats < 1 or len(set(workers)) != len(workers) or any(worker < 1 for worker in workers):
        parser.error("Use positive repeats and distinct positive worker counts")
    shards = args.shards_root.resolve()
    corpus = args.corpus.resolve()
    if not shards.is_dir():
        raise FileNotFoundError(shards)
    input_keys = (corpus / "manifest.txt").read_text().splitlines()
    if len(input_keys) != len({key.rsplit("v", 1)[0] for key in input_keys}):
        raise ValueError("The corpus must contain distinct paper IDs")
    shard_keys = []
    for path in sorted(shards.glob("pilot-*/manifest.txt")):
        shard_keys.extend(path.read_text().splitlines())
    if sorted(shard_keys) != sorted(input_keys):
        raise ValueError("Shards must cover the corpus exactly once")
    metadata = dict(commit=command(["git", "rev-parse", "HEAD"], cwd=ROOT), container=CONTAINER,
                    branch=command(["git", "branch", "--show-current"], cwd=ROOT),
                    harnessSha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                    jarSha256=hashlib.sha256(SERVICE_JAR.read_bytes()).hexdigest(),
                    javaVersion=command([str(args.java_home / "bin/java"), "-version"], stderr=subprocess.STDOUT),
                    host=command(["uname", "-a"]), cpuCount=os.cpu_count(),
                    hostMemoryBytes=command(["sysctl", "-n", "hw.memsize"]),
                    docker=command(["docker", "info", "--format", "{{.NCPU}} CPUs, {{.MemTotal}} bytes"]),
                    postgres=sql("SELECT version()"),
                    manifestSha256=hashlib.sha256((corpus / "manifest.txt").read_bytes()).hexdigest(),
                    htmlBytes=sum(path.stat().st_size for path in corpus.glob("*.html")),
                    paperCount=len(input_keys), expectedPaperTokens=8000, corpus=str(corpus),
                    workerCounts=workers, repeats=args.repeats, dbTrace=args.db_trace, pollMs=100, shardCount=len(list(shards.glob("pilot-*/manifest.txt"))),
                    embeddingBatch=16, embeddingWindowBatches=4, chunkTokens=256, overlap=64, dimensions=384,
                    datasourceMaximumPoolSize=10, heap="512MiB initial, 4GiB max", hnsw="maintained during insertion",
                    timing="first HTTP submission through observation of every completed job; JVM startup and warm-up excluded")
    (args.out / "settings.json").write_text(json.dumps(metadata, indent=2) + "\n")
    results = []
    order = [worker for worker in [1, 4, 16, 2, 8] if worker in workers]
    order += [worker for worker in workers if worker not in order]
    with (args.out / "trials.csv").open("x", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=FIELDS)
        writer.writeheader()
        stream.flush()
        for repeat in range(1, args.repeats + 1):
            rotation = (repeat - 1) % len(order)
            for worker in order[rotation:] + order[:rotation]:
                print("START repeat=" + str(repeat) + " workers=" + str(worker), flush=True)
                result = trial(worker, repeat, args.out, shards, len(input_keys), args.java_home, args.profile, args.db_trace)
                if not results:
                    metadata["vectorExtension"] = sql("SELECT extversion FROM pg_extension WHERE extname='vector'")
                    metadata["passageIndexes"] = sql("SELECT indexdef FROM pg_indexes WHERE tablename='passages' ORDER BY indexname")
                    (args.out / "settings.json").write_text(json.dumps(metadata, indent=2) + "\n")
                writer.writerow({field: result[field] for field in FIELDS})
                stream.flush()
                results.append(result)
                write_summary(args.out, results)
                print("DONE workers=" + str(worker) + " seconds=" + format(result["elapsedSeconds"], ".3f") +
                      " vectors=" + str(result["vectors"]) + " indexed_threads=" + str(result["indexThreads"]), flush=True)
    print(json.dumps(write_summary(args.out, results), indent=2), flush=True)


if __name__ == "__main__":
    main()
