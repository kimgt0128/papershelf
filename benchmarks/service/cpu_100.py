"""Compare 10-paper and single-paper queue jobs on the same 100-paper CPU workload."""
import argparse
import csv
import hashlib
import json
import os
from pathlib import Path
import subprocess
import time
from types import SimpleNamespace

import thread_scaling as service


ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "runs/thread-scaling-300-20261202"
PAPER_COUNT = 100
SHARDS = [f"pilot-{i}" for i in range(1, PAPER_COUNT // 10 + 1)]


def main(tickets=False):
    name="cpu-100-tickets-20261203" if tickets else "cpu-100-20261203"
    db_port, app_port = (25441,28101) if tickets else (25440,28100)
    OUT=ROOT/"runs"/name
    DB="papershelf-"+name
    URL=f"http://127.0.0.1:{app_port}"
    OUT.mkdir(exist_ok=True)
    result = OUT / "result.json"
    if result.exists():
        print(result.read_text())
        return
    service.CONTAINER = DB
    label = name
    service.verify_benchmark_db(label, db_port)
    inputs = OUT / "shards"
    inputs.mkdir(exist_ok=True)
    keys = []
    for name in [*SHARDS, "warmup"]:
        source = SOURCE / "shards" / name
        link = inputs / name
        if not tickets or name=="warmup":
            if not link.exists():
                link.symlink_to(source, target_is_directory=True)
            assert link.resolve() == source.resolve()
        if name in SHARDS:
            docs = (source / "manifest.txt").read_text().splitlines()
            assert len(docs) == 10
            keys.extend(docs)
    assert len(keys) == len(set(keys)) == PAPER_COUNT
    (OUT / "manifest.txt").write_text("\n".join(keys) + "\n")
    job_names=SHARDS
    if tickets:
        job_names=[]
        for i,key in enumerate(keys,1):
            ticket=f"ticket-{i:03d}"
            path=inputs/ticket
            path.mkdir(exist_ok=True)
            (path/"manifest.txt").write_text(key+"\n")
            html=path/(key+".html")
            source=SOURCE/"corpus-300"/html.name
            if not html.exists():
                html.symlink_to(source)
            assert html.resolve()==source.resolve() and source.is_file()
            job_names.append(ticket)
    with (SOURCE / "token-profile.csv").open() as stream:
        profile = {r["paper_id"]+"v"+r["version"]: r for r in csv.DictReader(stream)}
    expected = sum(int(profile[k]["chunks"]) for k in keys)
    tokens = sum(int(profile[k]["body_tokens"]) for k in keys)
    jar = SOURCE / "measured-app.jar"
    sha = hashlib.sha256(jar.read_bytes()).hexdigest()
    assert sha == json.loads((SOURCE / "measured/settings.json").read_text())["jarSha256"]
    java = Path(os.environ["JAVA_HOME"]) / "bin/java"
    args = [java, "-Xms512m", "-Xmx4g", "-jar", jar, "--server.address=127.0.0.1", f"--server.port={app_port}",
            f"--spring.datasource.url=jdbc:postgresql://127.0.0.1:{db_port}/papershelf",
            "--papershelf.worker-count=4", "--papershelf.poll-ms=100", "--papershelf.corpus-root="+str(inputs),
            "--papershelf.chunk.max-tokens=256", "--papershelf.chunk.overlap-tokens=64", "--papershelf.chunk.strategy=WINDOW",
            "--papershelf.embedding-dimensions=384", "--papershelf.embedding-batch-size=16", "--papershelf.embedding-window-batches=4"]
    with (OUT / "service.log").open("w") as log:
        proc = subprocess.Popen(args, cwd=ROOT,
                                stdout=log, stderr=subprocess.STDOUT)
        try:
            for _ in range(240):
                if proc.poll() is not None:
                    raise RuntimeError("CPU service exited")
                try:
                    if service.api(URL, "/actuator/health", 1).get("status") == "UP":
                        break
                except OSError:
                    pass
                time.sleep(.25)
            else:
                raise TimeoutError("Service health")
            assert service.counts()["papers"] == 0
            opts = SimpleNamespace(base=URL, timeout=30, job_timeout=900, shard=["warmup"])
            assert service.track_ingest(opts, time.monotonic())[0]["status"] == "COMPLETED"
            assert service.counts()["papers"] == 1
            service.clear_benchmark_rows(label, db_port)
            assert service.counts()["vectors"] == 0
            index = service.sql("SELECT indisready AND indisvalid,pg_get_indexdef(indexrelid) FROM pg_index WHERE indexrelid='passages_embedding_hnsw'::regclass")
            assert index.startswith("t|") and "USING hnsw (embedding vector_cosine_ops)" in index
            offset = (OUT / "service.log").stat().st_size
            opts.shard = job_names
            start = time.monotonic()
            jobs = service.track_ingest(opts, start)
            elapsed = time.monotonic() - start
            (OUT / "jobs.json").write_text(json.dumps(jobs, indent=2))
            assert len(jobs)==len(job_names) and all(j["status"]=="COMPLETED" and not j.get("pollErrors") for j in jobs)
            counts = service.counts()
            ids = service.sql("SELECT paper_id || 'v' || version FROM paper_versions").splitlines()
            assert set(ids)==set(keys) and counts["papers"]==PAPER_COUNT and counts["vectors"]==counts["distinctKeys"]==expected
            rows = [json.loads(line) for line in (OUT / "service.log").read_bytes()[offset:].splitlines() if b'"message":"paper.index.batches"' in line]
            assert len(rows)==PAPER_COUNT and sum(r["chunks"] for r in rows)==expected
            metrics = dict(**counts, elapsedMs=elapsed*1000, vectorsPerSecond=expected/elapsed,
                           bodyTokens=tokens, workers=4, jobs=len(job_names), hnsw=index, jarSha256=sha,
                           embeddingSumMs=sum(r["embedding_ms"] for r in rows), jdbcSumMs=sum(r["jdbc_batch_ms"] for r in rows))
            result.write_text(json.dumps(metrics,indent=2)+"\n")
            print(result.read_text(),flush=True)
        finally:
            service.stop_service(proc)


if __name__ == "__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--paper-tickets", action="store_true")
    main(parser.parse_args().paper_tickets)
