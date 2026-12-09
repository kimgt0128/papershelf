"""Run isolated real HTTP ingestion trials; use a separate fixed 60-paper workload for expensive tracing."""
import ast
import ctypes
from pathlib import Path
import json
import os
import re
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

from prepare import ROOT, RUN, BASE, CP, JDK, NATIVE
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import thread_scaling as service

DB="papershelf-stage-cpu-300-20261203"
URL="http://127.0.0.1:28093"
XC="/Applications/Xcode.app/Contents/Developer/usr/bin/xctrace"
service.CONTAINER=DB
service.BASE=URL
def empty():
    service.clear_benchmark_rows("thread-benchmark", 25435)

def shards(diagnostic):
    original=BASE/"shards"
    if not diagnostic:return original
    target=RUN/"diagnostic-shards"
    target.mkdir(exist_ok=True)
    for path in original.glob("*/manifest.txt"):
        sub=target/path.parent.name
        sub.mkdir(exist_ok=True)
        keys=path.read_text().splitlines()[:2]
        (sub/"manifest.txt").write_text("\n".join(keys)+"\n")
        for k in keys:
            dest=sub/(k+".html")
            if not dest.exists():dest.symlink_to((path.parent/dest.name).resolve())
    return target

def native_cpu(pid,tids):
    proc=ctypes.CDLL("/usr/lib/libproc.dylib").proc_pidinfo
    proc.argtypes=[ctypes.c_int,ctypes.c_int,ctypes.c_uint64,ctypes.c_void_p,ctypes.c_int]
    result={}
    for tid in tids:
        buffer=ctypes.create_string_buffer(512)
        if proc(pid,15,tid,buffer,512)>0:
            data=(ctypes.c_uint64*2).from_buffer(buffer)
            result[str(tid)]=sum(data)/1e9
    return result

def run(name,w,diagnostic=False,smoke=False):
    root=RUN/name
    if (root/"result.json").exists():return
    root.mkdir(exist_ok=True)
    shard=shards(diagnostic or smoke)
    jobs=sorted(x.name for x in shard.glob("pilot-*"))
    if smoke: jobs=jobs[:2]
    expected=sum(len((shard/j/"manifest.txt").read_text().splitlines()) for j in jobs)
    empty()
    params=["--server.address=127.0.0.1","--server.port=28093",
            "--spring.datasource.url=jdbc:postgresql://127.0.0.1:25435/papershelf?ApplicationName=papershelf-bench",
            "--papershelf.worker-count="+str(w),"--papershelf.poll-ms=100","--papershelf.corpus-root="+str(shard),
            "--papershelf.chunk.max-tokens=256","--papershelf.chunk.overlap-tokens=64","--papershelf.chunk.strategy=WINDOW",
            "--papershelf.embedding-dimensions=384","--papershelf.embedding-batch-size=16","--papershelf.embedding-window-batches=4",
            "--management.endpoints.web.exposure.include=health,metrics"]
    env=dict(os.environ,STAGE_NATIVE=str(NATIVE))
    logpath=root/"service.log"
    trace=None
    print("START",name,expected,flush=True)
    with logpath.open("w") as log:
        proc=subprocess.Popen([JDK/"bin/java","-Xms512m","-Xmx4g","-cp",CP,"io.github.kimgt0128.papershelf.PaperShelfApplication",*params],cwd=ROOT,env=env,stdout=log,stderr=subprocess.STDOUT)
        try:
            for _ in range(240):
                if proc.poll() is not None:raise RuntimeError("Startup failed "+name)
                try:
                    if service.api(URL,"/actuator/health",1).get("status")=="UP":break
                except OSError:pass
                time.sleep(.25)
            else:raise TimeoutError("Application health")
            args=SimpleNamespace(base=URL,timeout=30,job_timeout=1500,shard=["warmup"])
            assert service.track_ingest(args,time.monotonic())[0]["status"]=="COMPLETED"
            empty()
            assert service.counts()["vectors"]==0
            hnsw=service.sql("SELECT indisready AND indisvalid FROM pg_index WHERE indexrelid='passages_embedding_hnsw'::regclass")
            assert hnsw=="t"
            warm=logpath.read_text()
            assert " vectors " in warm and " metadata " in warm and " onnx," in warm
            ids=ast.literal_eval(re.search(r'^SESSION_THREADS (\[.*\])',warm,re.M).group(1))
            offset=logpath.stat().st_size
            trace_log=None
            if diagnostic:
                cmd=[JDK/"bin/jcmd",str(proc.pid),"JFR.start","name=stage","settings=profile","jdk.JavaMonitorEnter#threshold=1ms","jdk.ThreadPark#threshold=1ms","filename="+str(root/"locks.jfr")]
                (root/"jfr-start.txt").write_text(service.command(cmd))
                trace_log=(root/"trace.log").open("w")
                trace=subprocess.Popen([XC,"record","--template","System Trace","--attach",str(proc.pid),"--time-limit","15s","--no-prompt","--output",str(root/"cpu.trace")],stdout=trace_log,stderr=subprocess.STDOUT)
            stopped=threading.Event()
            samples=[]
            sampler=threading.Thread(target=service.sample_resources,args=(proc,stopped,samples,False,False),daemon=True)
            sampler.start()
            args.shard=jobs
            c0=native_cpu(proc.pid,ids)
            p0=service.process_cpu_seconds([str(proc.pid)])[str(proc.pid)]
            clock0=time.time_ns()
            start=time.monotonic()
            try: observed=service.track_ingest(args,start)
            finally:
                elapsed=time.monotonic()-start
                clock1=time.time_ns()
                stopped.set()
            c1=native_cpu(proc.pid,ids)
            p1=service.process_cpu_seconds([str(proc.pid)])[str(proc.pid)]
            sampler.join(timeout=10)
            snapshot=service.counts()
            if diagnostic:
                service.command([JDK/"bin/jcmd",str(proc.pid),"JFR.stop","name=stage"])
                code=trace.wait(timeout=120);trace_log.close()
                (root/"trace-exit.txt").write_text(str(code))
            spanlog=logpath.read_bytes()[offset:].decode()
            (root/"spans.txt").write_text("".join(line+"\n" for line in spanlog.splitlines() if line.startswith("STAGES ")))
            assert len(re.findall("^STAGES .*? vectors ",spanlog,re.M))==expected
            assert len(re.findall("^STAGES .*? metadata ",spanlog,re.M))==expected
            assert all(j["status"]=="COMPLETED" and not j.get("pollErrors") for j in observed)
            assert snapshot["papers"]==expected and snapshot["distinctKeys"]==snapshot["vectors"]
            if expected==300:assert snapshot["vectors"]==32881 and snapshot["vectorsChecksum"]=="d89f31e0699cb2445f94f8835b40d49f"
            data=dict(name=name,workers=w,elapsed=elapsed,startEpochNs=clock0,endEpochNs=clock1,pid=proc.pid,
                      sessionThreadIds=ids,sessionThreadCpuSeconds={k:c1[k]-v for k,v in c0.items() if k in c1},
                      processCpuSeconds=p1-p0,samples=samples,jobs=observed,hnswReady=True,**snapshot)
            (root/"result.json").write_text(json.dumps(data,indent=2))
            print("DONE",name,round(elapsed,2),snapshot["vectors"],flush=True)
        finally:
            if trace is not None and trace.poll() is None:trace.terminate()
            service.stop_service(proc)

if __name__=="__main__":
    for name in sys.argv[1:]:
        run(name,int(name.split("-w")[1]),name.startswith("trace"),name.startswith("smoke"))
