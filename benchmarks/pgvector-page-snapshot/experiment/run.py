"""Compare the native pgvector shared-buffer patch using real Spring service requests."""
import argparse
from contextlib import contextmanager
import csv
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import secrets
import socket
import subprocess
import sys
import time
from types import SimpleNamespace
from urllib.error import URLError
from zipfile import ZipFile

from index_pages import verify_index


HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
sys.path.insert(0, str(REPO / "scripts"))
from bench_service import api, track_ingest
from jvm_metrics import JvmMetrics

ORDER = "ABBABAABABBA"
VARIANTS = {"A": "upstream", "B": "snapshot"}
HASHES = {
    "manifest": "9c4d5e0b4566cb89cdc3e7b7d2aaeaba5c860c198d3b8572fa6d26698ec95f65",
    "model": "e3dde332c13808c718680e7bf74a574e7e5d06f55bd6e1527e51509dcb8206f3",
    "tokenizer": "da0e79933b9ed51798a3ae27893d3c5fa4a201126cef75586296df9b4d2c62a0",
}
SQL_FINGERPRINT = """
SELECT json_build_object(
  'papers', (SELECT count(*) FROM paper_versions),
  'tickets', (SELECT count(*) FROM ingest_paper_tickets WHERE status='COMPLETED'),
  'remaining', (SELECT remaining_tickets FROM ingest_jobs),
  'paragraphs', (SELECT count(*) FROM paper_paragraphs),
  'profile', (SELECT profile FROM passage_index_profile),
  'vectors', count(*),
  'keyTextChecksum', md5(string_agg(md5(paper_id||':'||version||':'||paragraph_id||':'||start_offset||':'||text),
                                    '' ORDER BY paper_id,version,paragraph_id,start_offset)),
  'vectorChecksum', md5(string_agg(md5(paper_id||':'||version||':'||paragraph_id||':'||start_offset||':'||embedding::text),
                                   '' ORDER BY paper_id,version,paragraph_id,start_offset)))
FROM passages;
"""


def cmd(*args, stdin=None):
    return subprocess.check_output(args, input=stdin, text=True).strip()


def save(path, value):
    path.write_text(json.dumps(value, indent=2) + "\n")


def sha(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def cpu_ms(pid):
    parts = cmd("ps", "-o", "time=", "-p", str(pid)).split(":")
    seconds = 0
    for part in parts:
        seconds = 60 * seconds + float(part)
    return 1000 * seconds


def pg_resources(container):
    usage = cmd("docker", "exec", container, "cat", "/sys/fs/cgroup/cpu.stat")
    cpu = dict(line.split() for line in usage.splitlines())
    memory = cmd("docker", "exec", container, "cat", "/sys/fs/cgroup/memory.current")
    return dict(cpuUsec=int(cpu["usage_usec"]), memoryBytes=int(memory))


def profile_samples(container):
    logs = subprocess.check_output(["docker", "logs", container], stderr=subprocess.STDOUT, text=True)
    fields = ("loads", "distance_calls", "acquire_ns", "held_ns")
    pattern = "PGV_PAGE_PROFILE " + " ".join(field + r"=(\d+)" for field in fields)
    return [dict(zip(fields, map(int, row))) for row in re.findall(pattern, logs)]


@contextmanager
def server(image):
    token = secrets.token_hex(7)
    name = "papershelf-native-hnsw-" + token
    password = secrets.token_hex(24)
    cmd("docker", "run", "--rm", "-d", "--name", name, "--label", "papershelf.native.hnsw=" + token,
        "-e", "POSTGRES_USER=papershelf", "-e", "POSTGRES_PASSWORD=" + password,
        "-p", "127.0.0.1::5432", image)
    try:
        for _ in range(200):
            if subprocess.run(["docker", "exec", name, "pg_isready", "-h", "127.0.0.1", "-U", "papershelf"],
                              capture_output=True).returncode == 0:
                break
            time.sleep(.15)
        else:
            raise TimeoutError("Isolated PostgreSQL did not start")
        sql_command = ("docker", "exec", "-i", name, "psql", "-XqAt", "-v", "ON_ERROR_STOP=1", "-U", "papershelf", "-d", "papershelf")
        def sql(statement):
            return cmd(*sql_command, stdin=statement)
        so = cmd("docker", "exec", name, "sh", "-c", 'sha256sum "$(pg_config --pkglibdir)/vector.so"').split()[0]
        db_port = cmd("docker", "port", name, "5432/tcp").split(":")[-1]
        yield name, password, db_port, so, sql
    finally:
        label = cmd("docker", "inspect", "--format", '{{index .Config.Labels "papershelf.native.hnsw"}}', name)
        if label == token:
            cmd("docker", "stop", name)


@contextmanager
def service(args, base, port, db_port, password, folder):
    options = [Path(os.environ["JAVA_HOME"]) / "bin/java", "-Xms512m", "-Xmx4g", "-jar", args.jar,
               "--server.address=127.0.0.1", f"--server.port={port}",
               f"--spring.datasource.url=jdbc:postgresql://127.0.0.1:{db_port}/papershelf",
               f"--papershelf.corpus-root={args.out / 'corpus'}", f"--papershelf.model-dir={args.model}",
               "--papershelf.worker-count=8", "--papershelf.poll-ms=100", "--papershelf.embedding-batch-size=16",
               "--papershelf.embedding-sort-by=TOKENS", "--papershelf.embedding-window-batches=8",
               "--papershelf.embedding-dimensions=384", "--papershelf.chunk.strategy=WINDOW",
               "--papershelf.chunk.max-tokens=256", "--papershelf.chunk.overlap-tokens=64",
               "--logging.level.io.github.kimgt0128.papershelf.ingest=DEBUG"]
    with (folder / "service.log").open("wb") as log:
        proc = subprocess.Popen(options, env={**os.environ, "PAPERSHELF_DB_PASSWORD": password},
                                cwd=REPO, stdout=log, stderr=subprocess.STDOUT)
        try:
            for _ in range(240):
                if proc.poll() is not None:
                    raise RuntimeError(f"Service exited during startup, see {folder}/service.log")
                try:
                    if api(base, "/actuator/health", 1)["status"] == "UP":
                        break
                except (URLError, OSError):
                    pass
                time.sleep(.25)
            else:
                raise TimeoutError("Service failed to become healthy")
            yield proc
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()


def submit(base, shard):
    opts = SimpleNamespace(base=base, shard=[shard], timeout=30, job_timeout=1200)
    start = time.monotonic()
    jobs = track_ingest(opts, start)
    elapsed = 1000 * (time.monotonic() - start)
    assert len(jobs) == 1 and jobs[0]["status"] == "COMPLETED" and not jobs[0].get("pollErrors"), jobs
    return elapsed, jobs[0]


def prepare_inputs(args):
    ids = (args.corpus / "manifest.txt").read_text().splitlines()
    assert len(set(ids)) == len(ids) == 100 and sha(args.corpus / "manifest.txt") == HASHES["manifest"]
    with (args.corpus / "inventory.csv").open() as stream:
        inventory = list(csv.DictReader(stream))
    assert [r["paper_id"] for r in inventory] == ids
    assert all(sha(args.corpus / (r["paper_id"] + ".html")) == r["sha256"] for r in inventory)
    assert sha(args.model / "model.onnx") == HASHES["model"] and sha(args.model / "tokenizer.json") == HASHES["tokenizer"]
    with ZipFile(args.jar) as jar:
        assert not any("BenchHnsw" in name or "hnswlib" in name for name in jar.namelist())
    root = args.out / "corpus"
    warm = root / "warmup"
    warm.mkdir(parents=True, exist_ok=True)
    if not (root / "ticket-100").exists():
        (root / "ticket-100").symlink_to(args.corpus, target_is_directory=True)
    assert (root / "ticket-100").resolve() == args.corpus
    (warm / "manifest.txt").write_text(ids[0] + "\n")
    first = ids[0] + ".html"
    if not (warm / first).exists():
        (warm / first).symlink_to(args.corpus / first)
    assert (warm / first).resolve() == args.corpus / first
    return ids


def papers(folder, offset, ids):
    with (folder / "service.log").open("rb") as stream:
        stream.seek(offset)
        logs = [json.loads(line) for line in stream if line.startswith(b"{")]
    stages = [r for r in logs if r["message"] == "paper.index.batches"]
    assert len(stages) == len(ids) and {r["paper_id"] + "v" + str(r["version"]) for r in stages} == set(ids)
    assert all((r["batch_size"], r["window_batches"], r["sort_by"]) == (16, 8, "TOKENS") for r in stages)
    fields = ("paper_id", "version", "chunks", "embedding_ms", "jdbc_batch_ms", "model_calls", "input_tokens",
              "padding_slots", "model_input_slots", "thread_name")
    save(folder / "papers.json", [{k: r[k] for k in fields} for r in stages])
    totals = {k: sum(r[k] for r in stages) for k in fields[2:-1]}
    assert (totals["chunks"], totals["model_calls"], totals["input_tokens"], totals["padding_slots"]) == (11264, 749, 1080501, 221224)
    totals["ticketBackoffs"] = sum(r["message"] == "ingest.claim.backoff" for r in logs)
    return totals


def db_settings(sql):
    names = "'shared_buffers','effective_cache_size','maintenance_work_mem','work_mem','fsync','synchronous_commit'," \
            "'full_page_writes','wal_level','autovacuum','max_connections','block_size','server_version','max_parallel_workers'"
    pg = json.loads(sql(f"SELECT json_object_agg(name,setting) FROM pg_settings WHERE name IN ({names})"))
    pg["extension"] = sql("SELECT extversion FROM pg_extension WHERE extname='vector'")
    pg["index"] = sql("SELECT pg_get_indexdef('passages_embedding_hnsw'::regclass)")
    pg["readyValid"] = sql("SELECT indisready AND indisvalid FROM pg_index WHERE indexrelid='passages_embedding_hnsw'::regclass")
    assert pg["extension"] == "0.8.7" and "vector_cosine_ops" in pg["index"] and pg["readyValid"] == "t"
    return pg


def quality(sql, folder):
    # Obtain the plan for the same correlated query expression with a singleton query vector.
    ref = "(SELECT embedding FROM passages ORDER BY paper_id,version,paragraph_id,start_offset LIMIT 1)"
    plan = json.loads(sql(f"SET enable_seqscan=off; SET hnsw.ef_search=64; EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) "
                          f"SELECT paper_id FROM passages ORDER BY embedding <=> {ref} LIMIT 11;"))
    assert any(r.get("Index Name") == "passages_embedding_hnsw" and r["Actual Rows"] > 0 for r in walk_plan(plan[0]["Plan"]))
    save(folder / "ann-plan.json", plan)
    ref = "(SELECT embedding FROM passages LIMIT 1)"
    plan = json.loads(sql(f"SET enable_seqscan=on; SET enable_indexscan=off; EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) "
                          f"SELECT paper_id FROM passages ORDER BY (embedding <=> {ref}) + 0 LIMIT 10;"))
    assert any(n["Node Type"] == "Seq Scan" and n["Actual Rows"] > 10 for n in walk_plan(plan[0]["Plan"]))
    save(folder / "exact-plan.json", plan)
    r = json.loads(sql((HERE / "verify.sql").read_text()))
    assert r["queries"] == 64 and r["count"] == r["uniqueNeighbors"] == 640 and 0 <= r["hits"] <= 640
    r["recallAt10"] = r["hits"] / r["count"]
    return r


def walk_plan(node):
    yield node
    for child in node.get("Plans", []):
        yield from walk_plan(child)


def run_one(args, slot, code, image, ids):
    variant = VARIANTS[code]
    folder = args.out / f"run{slot:02d}-{variant}"
    if (folder / "result.json").exists():
        return
    if folder.exists():
        folder.rename(folder.with_name(folder.name + "-incomplete-" + secrets.token_hex(3)))
    folder.mkdir()
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    base = f"http://127.0.0.1:{port}"
    with server(image) as (name, password, db_port, so_hash, sql):
        with service(args, base, port, db_port, password, folder) as proc:
            # Keep the index exactly as created by the application's native pgvector migration.
            assert sql("SELECT count(*) FROM passages") == "0"
            pg = db_settings(sql)
            save(folder / "pg-settings.json", pg)
            before, job = submit(base, "warmup")
            warm = json.loads(sql(SQL_FINGERPRINT))
            assert warm["papers"] == warm["tickets"] == 1 and warm["vectors"] == 63
            check = verify_index(sql)
            assert check["indexedHeapRows"] == 63
            save(folder / "warmup.json", dict(elapsedMs=before, vectors=63, job=job, physicalIndex=check))
            sql("TRUNCATE ingest_paper_tickets,ingest_jobs,passages,paper_paragraphs,paper_versions RESTART IDENTITY;")
            assert sql("SELECT (SELECT count(*) FROM passages)+(SELECT count(*) FROM ingest_jobs)") == "0"
            index_size = "SELECT pg_relation_size('passages_embedding_hnsw')"
            empty_bytes = int(sql(index_size))
            offset = (folder / "service.log").stat().st_size
            print(f"START {folder.name} vector.so={so_hash[:12]} warm63 verified", flush=True)
            if args.smoke:
                save(folder / "result.json", dict(variant=variant, image=image, soSha256=so_hash, warmVectors=63, emptyBytes=empty_bytes))
                return
            log_start = profile_samples(name) if args.diag else []
            with JvmMetrics(proc.pid, folder / "jvm.csv") as probe:
                pg_before = pg_resources(name)
                cpu_before = cpu_ms(proc.pid)
                elapsed, job = submit(base, "ticket-100")
                cpu_after = cpu_ms(proc.pid)
                pg_after = pg_resources(name)
            save(folder / "http.json", dict(elapsedMs=elapsed, job=job))
            counters = None
            if args.diag:
                logs = profile_samples(name)
                assert logs[:len(log_start)] == log_start
                samples = logs[len(log_start):]
                assert len(samples) == len(ids), (len(samples), len(ids))
                assert all(r["loads"] > 0 for r in samples)
                counters = {k: sum(s[k] for s in samples) for k in samples[0]}
                counters["transactions"] = len(samples)
                save(folder / "page-profile.json", dict(total=counters, samples=samples))
            jvm = probe.summary()
            assert jvm["status"] == "ok"
            save(folder / "jvm.json", jvm)
            stages = papers(folder, offset, ids)
            counts = json.loads(sql(SQL_FINGERPRINT))
            assert (counts["papers"], counts["tickets"], counts["remaining"], counts["vectors"], counts["paragraphs"]) == (100, 100, 0, 11264, 10824)
            assert counts["profile"] == "384/WINDOW/256/64/" + HASHES["model"] + "/" + HASHES["tokenizer"]
            assert counts["keyTextChecksum"] == "78d268f2cba9b1b9f54fc1e1b60b5fd4"
            assert int(sql(index_size)) > empty_bytes
            assert db_settings(sql) == pg
            idx = verify_index(sql)
            assert idx["indexedHeapRows"] == counts["vectors"]
            recall = quality(sql, folder)
            result = dict(slot=slot, pair=(slot+1)//2, variant=variant, image=image, soSha256=so_hash,
                          elapsedMs=elapsed, vectorsPerSecond=11264000 / elapsed, pgSettings=pg, data=counts,
                          stages=stages, jvm=jvm, serviceCpuMs=cpu_after-cpu_before, pgBefore=pg_before, pgAfter=pg_after,
                          pgCpuMs=(pg_after["cpuUsec"]-pg_before["cpuUsec"])/1000, physicalIndex=idx,
                          indexEmptyBytes=empty_bytes, indexBytes=int(sql(index_size)), recall=recall, pageProfile=counters)
            save(folder / "result.json", result)
            print(f"DONE {folder.name} {elapsed:.0f}ms JDBC={stages['jdbc_batch_ms']/100:.2f}ms/paper "
                  f"DB CPU={result['pgCpuMs']:.0f}ms physical={idx['indexedHeapRows']} Recall={recall['hits']}/640", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("--jar", type=Path, default=REPO / "build/libs/papershelf-0.0.1-SNAPSHOT.jar")
    parser.add_argument("--corpus", type=Path, default=REPO / "corpus/ticket-100")
    parser.add_argument("--model", type=Path, default=REPO / "models/minilm")
    parser.add_argument("--upstream", default="papershelf/pgvector-page-snapshot:0.8.7-upstream")
    parser.add_argument("--snapshot", default="papershelf/pgvector-page-snapshot:0.8.7-snapshot")
    parser.add_argument("--smoke", action="store_true")
    parser.add_argument("--diag", action="store_true", help="Run four ABBA trials with separately instrumented images")
    args = parser.parse_args()
    args.out, args.jar, args.corpus, args.model = [p.resolve() for p in (args.out, args.jar, args.corpus, args.model)]
    args.out.mkdir(parents=True, exist_ok=True)
    ids = prepare_inputs(args)
    suffix = "-diag" if args.diag else ""
    images = {key: cmd("docker", "image", "inspect", "--format", "{{.Id}}", getattr(args, variant) + suffix) for key, variant in VARIANTS.items()}
    assert images["A"] != images["B"]
    order = "AB" if args.smoke else ("ABBA" if args.diag else ORDER)
    env = dict(order=order, images=images, inputHashes=HASHES, jarSha256=sha(args.jar), host=platform.platform(),
               machine=platform.machine(), cores=os.cpu_count(), java=cmd(Path(os.environ["JAVA_HOME"]) / "bin/java", "--version"),
               workers=8, window=128, batch=16, chunk=256, overlap=64, modelDimensions=384, onnxIntraOp="default",
               m=16, efConstruction=64, efSearch=64, diagnostic=args.diag)
    state = args.out / "settings.json"
    if state.exists():
        assert json.loads(state.read_text()) == env, "Existing runs used different inputs, images or settings"
    save(state, env)
    for i, code in enumerate(order, 1):
        run_one(args, i, code, images[code], ids)


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Run without -O to keep the validation checks enabled")
    main()
