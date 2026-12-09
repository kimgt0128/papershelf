"""Two additional instrumented 100-paper TOKENS trials. Start after all uninstrumented trials."""
import ast
import ctypes
import json
import os
from pathlib import Path
import re
import secrets
import socket
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
from urllib.error import URLError
from prepare import OUT, TOKEN_OUTPUT, SOURCE, CORPUS_ROOT, JDK, CP, NATIVE, BUILD

sys.path.insert(0, str(SOURCE / "scripts"))
from bench_service import api, track_ingest

def cmd(*args):
    return subprocess.check_output(args, text=True).strip()

def save(path, data):
    path.write_text(json.dumps(data, indent=2) + "\n")

def container_counters(name):
    counters = {}
    for key in ("cpu", "io"):
        result = subprocess.run(["docker","exec",name,"cat",f"/sys/fs/cgroup/{key}.stat"],capture_output=True,text=True)
        if result.returncode:
            counters[key] = {"unavailable":result.stderr.strip()}
        elif key == "cpu":
            counters[key] = {k:int(v) for k,v in (line.split() for line in result.stdout.splitlines())}
        else:
            counters[key] = {}
            for line in result.stdout.splitlines():
                device, *fields = line.split()
                counters[key][device] = {k:int(v) for k,v in (s.split("=") for s in fields)}
    return counters

def db_counters(sql):
    return json.loads(sql("""SELECT json_build_object('sharedBlockReads',blks_read,'sharedBlockHits',blks_hit,
                'tempBytes',temp_bytes,'deadlocks',deadlocks,'tuplesInserted',tup_inserted,
                'blockSize',current_setting('block_size')::int,'trackIoTiming',current_setting('track_io_timing'),
                'walBytes',(SELECT wal_bytes FROM pg_stat_wal))
            FROM pg_stat_database WHERE datname=current_database()"""))

def thread_cpu(pid, tids):
    info = ctypes.CDLL("/usr/lib/libproc.dylib").proc_pidinfo
    info.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_uint64, ctypes.c_void_p, ctypes.c_int]
    result = {}
    for tid in tids:
        buf = ctypes.create_string_buffer(512)
        # PROC_PIDTHREADID64INFO returns proc_threadinfo for the native thread ID.
        if info(pid, 15, tid, buf, len(buf)) > 0:
            times = (ctypes.c_uint64 * 2).from_buffer(buf)
            result[str(tid)] = dict(cpuMs=sum(times) / 1e6, name=buf.raw[48:112].split(b"\0")[0].decode(errors="replace"))
    return result

def process_cpu(pid):
    value = 0.0
    for part in cmd("ps", "-p", str(pid), "-o", "time=").split(":"):
        value = value*60 + float(part)
    return value*1000

def sample_stacks(pid, logfile, offset, out, stopped):
    while not stopped.wait(1):
        with logfile.open("rb") as stream:
            stream.seek(offset)
            if stream.read().count(b'"message":"paper.index.batches"') < 20:
                continue
        result = subprocess.run(["/usr/bin/sample", str(pid), "2", "5", "-file", str(out / "native-stacks.txt")],
                                capture_output=True, text=True, timeout=25)
        save(out / "stack-capture.json", dict(exitCode=result.returncode,stderr=result.stderr,intervalMillis=5,
                                               durationSeconds=2))
        return

def execute(w, container, port, service_port, password):
    output = OUT / f"w{w}"
    output.mkdir()
    database = f"diagnosis_w{w}"
    cmd("docker","exec",container,"createdb","-U","papershelf",database)
    def sql(query):
        return cmd("docker","exec",container,"psql","-XAt","-v","ON_ERROR_STOP=1","-U","papershelf","-d",database,"-c",query)
    inputs = TOKEN_OUTPUT / "corpus"
    assert len((inputs/"ticket-100/manifest.txt").read_text().splitlines()) == 100
    base = f"http://127.0.0.1:{service_port}"
    args = SimpleNamespace(base=base, shard=["warmup"], timeout=30, job_timeout=600)
    env = {**os.environ, "PAPERSHELF_DB_PASSWORD":password,"STAGE_NATIVE":str(NATIVE)}
    log = output / "service.log"
    with log.open("wb") as stream:
        proc = subprocess.Popen([JDK/"bin/java","-Xms512m","-Xmx4g","-cp",CP,
               "io.github.kimgt0128.papershelf.PaperShelfApplication","--server.address=127.0.0.1",
               f"--server.port={service_port}",f"--spring.datasource.url=jdbc:postgresql://127.0.0.1:{port}/{database}",
               f"--papershelf.corpus-root={inputs}",f"--papershelf.model-dir={CORPUS_ROOT}/models/minilm",
               f"--papershelf.worker-count={w}","--papershelf.poll-ms=100","--papershelf.embedding-batch-size=16",
               "--papershelf.embedding-window-batches=8","--papershelf.embedding-sort-by=TOKENS",
               "--papershelf.embedding-dimensions=384","--papershelf.chunk.strategy=WINDOW",
               "--papershelf.chunk.max-tokens=256","--papershelf.chunk.overlap-tokens=64",
               "--logging.level.io.github.kimgt0128.papershelf.ingest=DEBUG"],stdout=stream,stderr=subprocess.STDOUT,
                cwd=CORPUS_ROOT,env=env)
        try:
            for _ in range(180):
                if proc.poll() is not None:
                    raise RuntimeError("startup failed: "+str(log))
                try:
                    if api(base,"/actuator/health",1)["status"]=="UP": break
                except (OSError, URLError):
                    pass
                time.sleep(.3)
            else: raise TimeoutError("service health")
            warm = track_ingest(args,time.monotonic())
            assert len(warm)==1 and warm[0]["status"]=="COMPLETED",warm
            sql("TRUNCATE ingest_paper_tickets,ingest_jobs,passages,paper_paragraphs,paper_versions RESTART IDENTITY")
            startlog = log.read_text()
            assert " chunk," in startlog and " onnx," in startlog and " commit," in startlog
            matches = re.findall(r"^SESSION_THREADS (\[.*?\])$",startlog,re.M)
            assert len(matches)==1, matches
            helpers=ast.literal_eval(matches[0])
            assert helpers and len(helpers)==len(set(helpers))
            time.sleep(1.1)
            offset=log.stat().st_size
            args.shard=["ticket-100"]
            halted=threading.Event()
            sample=threading.Thread(target=sample_stacks,args=(proc.pid,log,offset,output,halted),daemon=True)
            sample.start()
            print("START DIAGNOSTIC",w,flush=True)
            db0=db_counters(sql)
            container0=container_counters(container)
            pre=thread_cpu(proc.pid,helpers)
            cpu0=process_cpu(proc.pid)
            usage0=json.loads(cmd(BUILD/"rusage",str(proc.pid)))
            start=time.monotonic()
            try:
                jobs=track_ingest(args,start)
                elapsed=(time.monotonic()-start)*1000
            finally:
                halted.set()
            usage1=json.loads(cmd(BUILD/"rusage",str(proc.pid)))
            cpu1=process_cpu(proc.pid)
            post=thread_cpu(proc.pid,helpers)
            container1=container_counters(container)
            # PostgreSQL backends periodically publish cumulative database statistics after activity.
            time.sleep(1.1)
            db1=db_counters(sql)
            sample.join(timeout=26)
            assert len(jobs)==1 and jobs[0]["status"]=="COMPLETED" and not jobs[0].get("pollErrors"),jobs
            assert len(pre)==len(post)==len(helpers)
            with log.open("rb") as lines:
                lines.seek(offset)
                data=lines.read().decode()
            spans=[s for s in data.splitlines() if s.startswith("STAGES ")]
            assert len(spans)==200
            (output/"spans.txt").write_text("\n".join(spans)+"\n")
            batches=[json.loads(s) for s in data.splitlines() if '"message":"paper.index.batches"' in s]
            assert len(batches)==100 and sum(r["padding_slots"] for r in batches)==221224
            assert set(r["sort_by"] for r in batches)=={"TOKENS"}
            store=json.loads(sql("""SELECT json_build_object('papers',(SELECT count(*) FROM paper_versions),
                'completedTickets',(SELECT count(*) FROM ingest_paper_tickets WHERE status='COMPLETED'),
                'paragraphs',(SELECT count(*) FROM paper_paragraphs),'vectors',(SELECT count(*) FROM passages),
                'hnswReady',(SELECT indisready AND indisvalid FROM pg_index WHERE indexrelid='passages_embedding_hnsw'::regclass),
                'vectorChecksum',(SELECT md5(string_agg(md5(paper_id||':'||version||':'||paragraph_id||':'||
                 start_offset||':'||embedding::text),'' ORDER BY paper_id,version,paragraph_id,start_offset)) FROM passages))"""))
            ref=json.loads((TOKEN_OUTPUT / "run06-w4-tokens/result.json").read_text())
            for key in ("papers","completedTickets","paragraphs","vectors","vectorChecksum"): assert store[key]==ref[key],key
            assert store["hnswReady"]
            save(output/"result.json",dict(workers=w,elapsedMs=elapsed,vectorsPerSecond=store["vectors"]*1000/elapsed,
                 dbContainerStart=container0,dbContainerEnd=container1,dbStatsStart=db0,dbStatsEnd=db1,
                 processCpuMs=cpu1-cpu0,rusageStart=usage0,rusageEnd=usage1,helperStart=pre,helperEnd=post,
                 sessionThreadIds=helpers,pid=proc.pid,
                 modelCalls=sum(r["model_calls"] for r in batches),paddingSlots=221224,job=jobs[0],
                 logicalCores=int(cmd("sysctl","-n","hw.logicalcpu")),measuredLogStartByte=offset,**store))
            print("DONE DIAGNOSTIC",w,elapsed,flush=True)
        finally:
            proc.terminate()
            try: proc.wait(timeout=15)
            except subprocess.TimeoutExpired: proc.kill();proc.wait()

def main():
    image=json.loads((TOKEN_OUTPUT / "settings.json").read_text())["imageId"]
    password=secrets.token_hex(18)
    name="papershelf-token-sort-diagnosis-"+secrets.token_hex(5)
    cmd("docker","run","-d","--rm","--name",name,"-e","POSTGRES_USER=papershelf","-e","POSTGRES_PASSWORD="+password,
        "-p","127.0.0.1::5432",image)
    try:
        for _ in range(80):
            ready=subprocess.run(["docker","exec",name,"pg_isready","-h","127.0.0.1","-U","papershelf"],capture_output=True)
            if ready.returncode==0: break
            time.sleep(.25)
        else: raise TimeoutError("PostgreSQL")
        port=cmd("docker","port",name,"5432/tcp").split(":")[-1]
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            service_port=sock.getsockname()[1]
        for w in (4,8):
            if not (OUT/f"w{w}/result.json").exists():
                execute(w,name,port,service_port,password)
    finally:
        cmd("docker","stop",name)

if __name__=="__main__":
    main()
