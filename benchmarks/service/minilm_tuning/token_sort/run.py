"""Run from the checkout with local models and ticket-100 HTML. Set JAVA_HOME."""
import argparse
import csv
import json
import os
import secrets
import socket
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import URLError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from layout import BUILD_CHECKOUT, DATA_CHECKOUT as ROOT, TOKEN_OUTPUT
from common import JvmMetrics, api, cmd, compare_vectors, host_state, save, sha, submit

def trial_order():
    first = [(worker, mode) for worker, modes in [(1, ("CHARACTERS", "TOKENS")), (2, ("TOKENS", "CHARACTERS")),
             (4, ("CHARACTERS", "TOKENS")), (8, ("TOKENS","CHARACTERS"))] for mode in modes]
    return first + list(reversed(first))

def run(output):
    corpus = ROOT / "corpus/ticket-100"
    keys = (corpus / "manifest.txt").read_text().splitlines()
    inventory = list(csv.DictReader((corpus / "inventory.csv").open()))
    assert [r["paper_id"] for r in inventory] == keys and len(set(keys)) == len(keys) == 100
    assert all(sha(corpus / (r["paper_id"] + ".html")) == r["sha256"] for r in inventory)
    java = Path(os.environ["JAVA_HOME"]) / "bin/java"
    build = BUILD_CHECKOUT
    jar, = (build / "build/libs").glob("*-SNAPSHOT.jar")
    output.mkdir(exist_ok=True, parents=True)
    inputs = output / "corpus"
    inputs.mkdir()
    (inputs / "ticket-100").symlink_to(corpus, target_is_directory=True)
    warm = inputs / "warmup"
    warm.mkdir()
    (warm / "manifest.txt").write_text(keys[0] + "\n")
    (warm / (keys[0] + ".html")).symlink_to(corpus / (keys[0] + ".html"))
    tag = secrets.token_hex(5)
    name = "papershelf-token-sort-" + tag
    password = secrets.token_hex(18)
    env = {**os.environ, "PAPERSHELF_DB_PASSWORD": password}
    image = "pgvector/pgvector:pg17"
    cmd("docker", "run", "-d", "--rm", "--name", name, "--label", f"papershelf.window-benchmark={tag}",
        "-e", "POSTGRES_USER=papershelf", "-e", "POSTGRES_PASSWORD=" + password,
        "-p", "127.0.0.1::5432", image)
    try:
        db_port = cmd("docker", "port", name, "5432/tcp").split(":")[-1]
        for i in range(100):
            ready = subprocess.run(["docker", "exec", name, "pg_isready", "-h", "127.0.0.1",
                                    "-U", "papershelf"], capture_output=True)
            if ready.returncode == 0:
                break
            time.sleep(.2)
        else:
            raise TimeoutError("PostgreSQL startup")
        def sql(database, query):
            return cmd("docker", "exec", name, "psql", "-XAt", "-v", "ON_ERROR_STOP=1",
                       "-U", "papershelf", "-d", database, "-c", query)
        with socket.socket() as port_check:
            port_check.bind(("127.0.0.1", 0))
            app_port = port_check.getsockname()[1]
        base = f"http://127.0.0.1:{app_port}"
        save(output / "settings.json", {
            "lab": "Lab 3", "commit": cmd("git","-C",build,"rev-parse","HEAD"), "jarSha256": sha(jar),
            "modelSha256": sha(ROOT / "models/minilm/model.onnx"),
            "tokenizerSha256": sha(ROOT / "models/minilm/tokenizer.json"),
            "manifestSha256": sha(corpus / "manifest.txt"), "inputHtmlVerified": len(keys),
            "trialOrder": trial_order(), "windowSize": 128, "repetitions": 2, "warmupPaper": keys[0], "pollMs": 100,
            "chunkStrategy": "WINDOW", "chunkMaxTokens": 256, "overlapTokens": 64, "dimensions": 384,
            "embeddingBatchSize": 16, "windowBatches": 8, "httpStatusPollMs": 200,
            "os": cmd("sw_vers", "-productVersion"), "cpu": cmd("sysctl","-n","machdep.cpu.brand_string"),
            "cores": cmd("sysctl","-n","hw.logicalcpu"), "memoryBytes": cmd("sysctl","-n","hw.memsize"),
            "java": cmd(str(java), "--version"), "imageId": cmd("docker","inspect","--format","{{.Image}}",name),
            "container": name, "dbPort": db_port, "appPort": app_port, "output": str(output)})
        representatives = {}
        output_fingerprints = {}
        window_batches = 8
        for index, (workers, sort_by) in enumerate(trial_order(), 1):
            label = "chars" if sort_by == "CHARACTERS" else "tokens"
            trial = f"run{index:02d}-w{workers}-{label}"
            db = f"sort_r{index}"
            cmd("docker","exec",name,"createdb","-U","papershelf",db)
            d = output / trial
            d.mkdir()
            service_log = d / "service.log"
            with service_log.open("wb") as log:
                proc = subprocess.Popen([java, "-Xms512m", "-Xmx4g", "-jar", jar, "--server.address=127.0.0.1",
                    f"--server.port={app_port}", f"--spring.datasource.url=jdbc:postgresql://127.0.0.1:{db_port}/{db}",
                    f"--papershelf.corpus-root={inputs}", f"--papershelf.worker-count={workers}",
                    "--papershelf.poll-ms=100", "--papershelf.embedding-batch-size=16",
                    f"--papershelf.embedding-sort-by={sort_by}",
                    f"--papershelf.embedding-window-batches={window_batches}", "--papershelf.embedding-dimensions=384",
                    "--papershelf.chunk.strategy=WINDOW", "--papershelf.chunk.max-tokens=256",
                    "--papershelf.chunk.overlap-tokens=64", "--logging.level.io.github.kimgt0128.papershelf.ingest=DEBUG"],
                    env=env, cwd=ROOT, stdout=log, stderr=subprocess.STDOUT)
                try:
                    for i in range(240):
                        if proc.poll() is not None:
                            raise RuntimeError(f"Service exited. See {service_log}")
                        try:
                            if api(base, "/actuator/health", 1).get("status") == "UP":
                                break
                        except (URLError, OSError):
                            pass
                        time.sleep(.25)
                    else:
                        raise TimeoutError("Service startup")
                    warm_ms, warm_job = submit(base, "warmup")
                    save(d / "warmup.json", {"elapsedMs": warm_ms, "job": warm_job})
                    assert sql(db, "SELECT count(*) FROM paper_versions") == "1"
                    hnsw = json.loads(sql(db, """SELECT json_build_object('method',am.amname,'ready',i.indisready,
                      'valid',i.indisvalid,'definition',pg_get_indexdef(i.indexrelid)) FROM pg_index i
                      JOIN pg_class c ON c.oid=i.indexrelid JOIN pg_am am ON am.oid=c.relam
                      WHERE i.indexrelid='passages_embedding_hnsw'::regclass"""))
                    assert hnsw["ready"] and hnsw["valid"] and hnsw["method"] == "hnsw"
                    sql(db, "TRUNCATE ingest_paper_tickets,ingest_jobs,passages,paper_paragraphs,paper_versions RESTART IDENTITY")
                    assert sql(db, "SELECT (SELECT count(*) FROM paper_versions)+(SELECT count(*) FROM passages)+(SELECT count(*) FROM ingest_paper_tickets)+(SELECT count(*) FROM ingest_jobs)") == "0"
                    save(d / "host-before.json",host_state())
                    offset = service_log.stat().st_size
                    print(f"START {trial} {datetime.now(timezone.utc).isoformat()}", flush=True)
                    with JvmMetrics(proc.pid, d / "jvm.csv") as monitor:
                        elapsed, job = submit(base, "ticket-100")
                    metrics = monitor.summary()
                    cpu_begin, cpu_end = [monitor.rows[i]["process_cpu_ns"] for i in (0, -1)]
                    wall = monitor.rows[-1]["target_uptime_ms"] - monitor.rows[0]["target_uptime_ms"]
                    assert metrics["status"] == "ok" and cpu_end > cpu_begin >= 0 and wall > 0
                    cpu_ms = (cpu_end - cpu_begin) / 1e6
                    logical_cores = int(cmd("sysctl","-n","hw.logicalcpu"))
                    metrics["processCpu"] = dict(startNs=cpu_begin, endNs=cpu_end, deltaMs=cpu_ms,
                        observedWallMs=wall, meanCores=cpu_ms/wall, machineSharePct=100*cpu_ms/wall/logical_cores,
                        logicalCores=logical_cores)
                    save(d / "jvm.json", metrics)
                    save(d / "http.json", {"elapsedMs": elapsed, "job": job})
                    save(d / "host-after.json",host_state())
                    with service_log.open("rb") as s:
                        s.seek(offset)
                        logs = [json.loads(line) for line in s if line.startswith(b"{")]
                    papers = [r for r in logs if r["message"] == "paper.index.batches"]
                    backoffs = [r["retry_delay_ms"] for r in logs if r["message"] == "ingest.claim.backoff"]
                    assert {r["paper_id"] + "v" + str(r["version"]) for r in papers} == set(keys)
                    assert len(papers) == 100
                    assert all(r["batch_size"] == 16 and r["window_batches"] == window_batches and r["sort_by"] == sort_by for r in papers)
                    save(d / "papers.json", [{k:r[k] for k in ("paper_id","version","chunks","embedding_ms","jdbc_batch_ms","batch_size","window_batches","sort_by","model_calls","input_tokens","model_input_slots","padding_slots")} for r in papers])
                    result = json.loads(sql(db, """SELECT json_build_object(
                        'papers',(SELECT count(*) FROM paper_versions),
                        'tickets',(SELECT count(*) FROM ingest_paper_tickets),
                        'completedTickets',(SELECT count(*) FROM ingest_paper_tickets WHERE status='COMPLETED'),
                        'vectors',(SELECT count(*) FROM passages),
                        'paragraphs',(SELECT count(*) FROM paper_paragraphs),
                        'remainingTickets',(SELECT remaining_tickets FROM ingest_jobs),
                        'profile',(SELECT profile FROM passage_index_profile WHERE singleton),
                        'keyTextChecksum',(SELECT md5(string_agg(md5(paper_id||':'||version||':'||paragraph_id||':'||
                        start_offset||':'||text),'' ORDER BY paper_id,version,paragraph_id,start_offset)) FROM passages),
                        'vectorChecksum',(SELECT md5(string_agg(md5(paper_id||':'||version||':'||paragraph_id||':'||
                            start_offset||':'||embedding::text),'' ORDER BY paper_id,version,paragraph_id,start_offset)) FROM passages))"""))
                    assert result["tickets"] == result["completedTickets"] == result["papers"] == 100
                    assert result["remainingTickets"] == 0 and result["vectors"] == sum(r["chunks"] for r in papers) == 11264
                    result.update(trial=trial, sortBy=sort_by, workers=workers, jvmMetrics=metrics, hnsw=hnsw, windowBatches=window_batches,
                        modelCalls=sum(r["model_calls"] for r in papers), inputTokens=sum(r["input_tokens"] for r in papers),
                        modelInputSlots=sum(r["model_input_slots"] for r in papers),paddingSlots=sum(r["padding_slots"] for r in papers),
                        windowSize=window_batches*16, elapsedMs=elapsed, vectorsPerSecond=result["vectors"]*1000/elapsed,
                        embeddingSumMs=sum(r["embedding_ms"] for r in papers),
                        jdbcBatchSumMs=sum(r["jdbc_batch_ms"] for r in papers), backoffCount=len(backoffs),
                        backoffDelaysMs=backoffs, warmupMs=warm_ms, measuredLogStartByte=offset)
                    result["pass"] = 1 if index <= 8 else 2
                    result["matchesMaskReplay"] = (result["modelCalls"] == 749 and result["inputTokens"] == 1080501
                         and result["paddingSlots"] == {"CHARACTERS":391612,"TOKENS":221224}[sort_by])
                    save(d / "result.json", result)
                    fingerprint = (result["vectorChecksum"], result["keyTextChecksum"])
                    if fingerprint not in output_fingerprints:
                        output_fingerprints[fingerprint] = trial
                        representatives[trial] = db
                    assert result["paddingSlots"] == result["modelInputSlots"] - result["inputTokens"]
                    print(f"FINISH {trial} {elapsed:.2f}ms {result['vectorsPerSecond']:.3f} vectors/s CPU={cpu_ms/wall:.2f} cores",flush=True)
                finally:
                    proc.terminate()
                    try:
                        proc.wait(timeout=15)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait()
        try:
            compare_vectors(name, representatives, output)
        except Exception:
            save(output / "pending-comparison.json", dict(container=name, databases=representatives))
            raise
    finally:
        assert cmd("docker","inspect","--format",'{{index .Config.Labels "papershelf.window-benchmark"}}',name) == tag
        if not (output / "pending-comparison.json").exists():
            cmd("docker","stop",name)

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path, nargs="?", default=TOKEN_OUTPUT)
    run(parser.parse_args().out.resolve())
