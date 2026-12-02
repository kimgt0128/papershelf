"""A paired, warmed service and embedding-only comparison on the same Mac and corpus."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from types import SimpleNamespace

HERE=Path(__file__).resolve().parent
ROOT=HERE.parents[2]
sys.path.insert(0,str(HERE.parent))
import thread_scaling as service

RUN=ROOT/"runs/coreml-300-20261203"
BASE=ROOT/"runs/thread-scaling-300-20261202"
SHARDS=BASE/"shards"
JDK=Path(os.environ["JAVA_HOME"])
BOOT=ROOT/"runs/stage-cpu-300-20261203/build/BOOT-INF"
CLASSES=RUN/"classes"
CP=os.pathsep.join(map(str,(CLASSES,BOOT/"classes",BOOT/"lib/*")))
DB="papershelf-coreml-300-20261203"
URL="http://127.0.0.1:28098"
service.CONTAINER=DB
HNSW="SELECT pg_get_indexdef(indexrelid),indisvalid,indisready FROM pg_index WHERE indexrelid='passages_embedding_hnsw'::regclass"

def write(path,data):
    pending=path.with_suffix(".writing")
    pending.write_text(json.dumps(data,ensure_ascii=False,indent=2))
    pending.replace(path)

def verify_corpus():
    hashes=json.loads((ROOT/"runs/stage-cpu-300-20261203/corpus-sha256.json").read_text())
    assert len(hashes)==300
    ids=[]
    for manifest in sorted(SHARDS.glob("pilot-*/manifest.txt")):
        keys=manifest.read_text().splitlines()
        assert len(keys)==10
        for key in keys:
            assert hashlib.sha256((manifest.parent/(key+".html")).read_bytes()).hexdigest()==hashes[key]
        ids.extend(keys)
    assert len(ids)==300 and set(ids)==hashes.keys()
    ref=json.loads((BASE/"measured/settings.json").read_text())
    digest=lambda p:hashlib.sha256(p.read_bytes()).hexdigest()
    assert digest(BASE/"measured-app.jar")==ref["jarSha256"]
    assert digest(BASE/"corpus-300/manifest.txt")==ref["manifestSha256"]
    return dict(manifestSha256=ref["manifestSha256"],jarSha256=ref["jarSha256"],
                modelSha256=digest(ROOT/"models/minilm/model.onnx"),tokenizerSha256=digest(ROOT/"models/minilm/tokenizer.json"))

def guard_db():
    service.verify_benchmark_db("coreml-300-20261203",25438)

def clear():
    service.clear_benchmark_rows("coreml-300-20261203",25438)

def java(provider):
    return [str(JDK/"bin/java"),"-Xms512m","-Xmx4g","-XX:ErrorFile="+str(RUN/"hs_err_pid%p.log"),
            "-Dbench.provider="+provider,"-Dbench.format=NeuralNetwork","-cp",CP]

def embedding(provider,log):
    subprocess.run(java(provider)+["io.github.kimgt0128.papershelf.index.EmbedTrial",str(SHARDS)],
                   cwd=ROOT,stdout=log,stderr=subprocess.STDOUT,check=True)
    raw=Path(log.name).read_text()
    m=re.search(r"BENCH_RESULT papers=(\d+) vectors=(\d+) elapsedNs=(\d+)",raw)
    assert m and [int(m[1]),int(m[2])]==[300,32881]
    return dict(papers=300,vectors=32881,seconds=int(m[3])/1e9)

def reference(provider):
    # Keep the first CPU outputs in this private DB; compare every subsequent output with exactly the same chunk.
    if not service.sql("SELECT to_regclass('public.bench_cpu_reference')"):
        if provider!="cpu":raise ValueError("The first service trial must use CPU")
        service.sql("CREATE TABLE bench_cpu_reference AS SELECT paper_id,version,paragraph_id,start_offset,md5(text) AS text_hash,embedding FROM passages")
        service.sql("CREATE UNIQUE INDEX bench_cpu_ref_key ON bench_cpu_reference(paper_id,version,paragraph_id,start_offset)")
    values=service.sql("""WITH matched AS (
          SELECT 1-(p.embedding <=> r.embedding) AS cosine,md5(p.text)=r.text_hash AS same_text,
                 vector_dims(p.embedding) AS dims
          FROM passages p JOIN bench_cpu_reference r USING (paper_id,version,paragraph_id,start_offset))
        SELECT json_build_object('pairs',count(*),'sameText',count(*) FILTER(WHERE same_text),
           'valid384',count(*) FILTER(WHERE dims=384 AND cosine BETWEEN -1.00001 AND 1.00001),
           'minCosine',min(cosine),'p01Cosine',percentile_cont(.01) WITHIN GROUP (ORDER BY cosine),
           'meanCosine',avg(cosine)) FROM matched""")
    stats=json.loads(values)
    assert stats["pairs"]==stats["sameText"]==stats["valid384"]==32881
    return stats

def ingest(provider,log,out):
    clear()
    args=["--server.address=127.0.0.1","--server.port=28098",
          "--spring.datasource.url=jdbc:postgresql://127.0.0.1:25438/papershelf",
          "--papershelf.worker-count=4","--papershelf.poll-ms=100","--papershelf.corpus-root="+str(SHARDS),
          "--papershelf.chunk.max-tokens=256","--papershelf.chunk.overlap-tokens=64","--papershelf.chunk.strategy=WINDOW",
          "--papershelf.embedding-dimensions=384","--papershelf.embedding-batch-size=16","--papershelf.embedding-window-batches=4"]
    proc=subprocess.Popen(java(provider)+["io.github.kimgt0128.papershelf.PaperShelfApplication",*args],
                          cwd=ROOT,stdout=log,stderr=subprocess.STDOUT)
    try:
        for _ in range(540):
            if proc.poll() is not None:raise RuntimeError("Service failed: "+log.name)
            try:
                if service.api(URL,"/actuator/health",2).get("status")=="UP":break
            except OSError:pass
            time.sleep(.5)
        else:raise TimeoutError("Application health")
        opts=SimpleNamespace(base=URL,timeout=30,job_timeout=14400,shard=["warmup"])
        assert service.track_ingest(opts,time.monotonic())[0]["status"]=="COMPLETED"
        clear()
        assert service.counts()["vectors"]==0
        index=service.sql(HNSW)
        assert "USING hnsw (embedding vector_cosine_ops)" in index and index.endswith("|t|t")
        opts.shard=sorted(x.name for x in SHARDS.glob("pilot-*"))
        start=time.monotonic()
        jobs=service.track_ingest(opts,start)
        elapsed=time.monotonic()-start
        write(out/"jobs.json",jobs)
        assert len(jobs)==30 and all(j["status"]=="COMPLETED" and not j.get("pollErrors") for j in jobs)
        counts=service.counts()
        assert counts["papers"]==300 and counts["vectors"]==counts["distinctKeys"]==32881 and counts["paragraphs"]==30908
        return dict(**counts,seconds=elapsed,hnsw=index,comparison=reference(provider))
    finally:service.stop_service(proc)

def run():
    write(RUN/"inputs.json",verify_corpus())
    for n,order in [(1,["cpu","coreml"]),(2,["coreml","cpu"])]:
        for backend in order:
            for mode in ("embed","service"):
                dest=RUN/f"r{n}-{backend}-{mode}"
                dest.mkdir(exist_ok=True)
                if (dest/"result.json").exists():continue
                print("START",dest.name,flush=True)
                with (dest/"process.log").open("w") as f:
                    result=embedding(backend,f) if mode=="embed" else ingest(backend,f,dest)
                assert "BENCH_PROVIDER "+backend+" available=" in (dest/"process.log").read_text()
                result.update(trial=dest.name,provider=backend,mode=mode,repeat=n,workers=4,batch=16,
                              modelFormat="NeuralNetwork" if backend=="coreml" else None,
                              vectorsPerSecond=result["vectors"]/result["seconds"])
                write(dest/"result.json",result)
                print("DONE",dest.name,round(result["seconds"],3),round(result["vectorsPerSecond"],3),flush=True)

if __name__=="__main__":run()
