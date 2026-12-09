import hashlib
import json
import os
from pathlib import Path
import subprocess
from zipfile import ZipFile

SRC=Path(__file__).resolve().parent
ROOT=SRC.parents[2]
RUN=ROOT/"runs/stage-cpu-300-20261203"
BASE=ROOT/"runs/thread-scaling-300-20261202"
JDK=Path(os.environ["JAVA_HOME"])
BUILD=RUN/"build"
OVER=BUILD/"overlay"
CP=str(OVER)+":"+str(BUILD/"BOOT-INF/classes")+":"+str(BUILD/"BOOT-INF/lib/*")
NATIVE=BUILD/"libstage.dylib"

def replace(src,old,new):
    if src.count(old)!=1: raise ValueError(old)
    return src.replace(old,new)

def main():
    OVER.mkdir(parents=True,exist_ok=True)
    jar=BASE/"measured-app.jar"
    cfg=json.loads((BASE/"measured/settings.json").read_text())
    assert hashlib.sha256(jar.read_bytes()).hexdigest()==cfg['jarSha256']
    if not (BUILD/"BOOT-INF/lib").exists():
        with ZipFile(jar) as z:
            for name in z.namelist():
                if name.startswith(("BOOT-INF/classes/","BOOT-INF/lib/")): z.extract(name,BUILD)
    path=ROOT/"src/main/java/io/github/kimgt0128/papershelf/index"
    sources=[]
    for name in ["PassageVectorWriter","PaperParagraphStore"]:
        src=(path/(name+".java")).read_text()
        if name=="PaperParagraphStore":
            src=replace(src,"int inserted =","bench.StageProbe.paper(id,version,\"metadata\");\n        int inserted =")
        else:
            updates=[
                ("long embeddingNanos =","bench.StageProbe.paper(paper,version,\"vectors\");\n        long embeddingNanos ="),
                ("var vectors = embedWindow(window);","bench.StageProbe.start(0);\n            var vectors = embedWindow(window);\n            bench.StageProbe.end(0);"),
                ("var encoded = model.embed(group.stream().map(i -> window.get(i).text()).toList());","var texts = group.stream().map(i -> window.get(i).text()).toList();\n            bench.StageProbe.start(1);\n            var encoded = model.embed(texts);\n            bench.StageProbe.end(1);"),
                ("var rows = new ArrayList","bench.StageProbe.start(5);\n            var rows = new ArrayList"),
                ("long started = System.nanoTime();\n            jdbc.batchUpdate","bench.StageProbe.end(5);\n            bench.StageProbe.start(6);\n            long started = System.nanoTime();\n            jdbc.batchUpdate"),
                ("long finished = System.nanoTime();","long finished = System.nanoTime();\n            bench.StageProbe.end(6);")]
            for old,new in updates: src=replace(src,old,new)
        target=BUILD/(name+".java");target.write_text(src);sources.append(target)
    subprocess.run([JDK/"bin/javac","-parameters","-cp",CP,"-d",OVER,*SRC.glob("*.java"),*sources],check=True)
    # Read the unmodified dependencies on all builds.
    subprocess.run([JDK/"bin/java","-cp",str(BUILD/"BOOT-INF/lib/*")+":"+str(OVER),"Patch",OVER],check=True)
    subprocess.run(["clang","-dynamiclib","-O2","-I"+str(JDK/"include"),"-I"+str(JDK/"include/darwin"),SRC/"threads.c","-o",NATIVE],check=True)
    corpus=BASE/"corpus-300"
    manifest=(corpus/"manifest.txt").read_text().splitlines()
    def digest(f):return hashlib.sha256(f.read_bytes()).hexdigest()
    (RUN/"corpus-sha256.json").write_text(json.dumps({k:digest(corpus/(k+".html")) for k in manifest},indent=2))
    cfg.update(baseJarSha256=cfg.pop("jarSha256"),main="shared singleton; ORT default threads; no CPU quota",
               sourceSha256={f.name:digest(f) for f in SRC.iterdir() if f.is_file()},
               container="papershelf-stage-cpu-300-20261203",dbPort=25435,servicePort=28093,
               workerCounts=[1,2,4,8,16],repeats={"1":1,"2":1,"4":3,"8":3,"16":1},
               tracing="Every 300-paper trial logs stage wall/CPU spans. In round 1 observe.py also attaches System Trace for 12 s and JFR for 22 s after at least 120 papers. Rounds 2 and 3 use no profiler attachment.",
               diagnosticInputs="smoke/trace directories are isolated preflight workloads and excluded from the 300-paper comparisons")
    (RUN/"settings.json").write_text(json.dumps(cfg,indent=2))

if __name__=="__main__":main()
