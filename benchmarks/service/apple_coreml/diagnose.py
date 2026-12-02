"""Separate four-worker diagnostic. Exports the target process's ORT and Metal evidence."""
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from measure import BOOT,JDK,ROOT,RUN,SHARDS

XC="/Applications/Xcode.app/Contents/Developer/usr/bin/xctrace"
def run(provider="coreml"):
    if provider not in ("coreml","cpu"):raise ValueError(provider)
    D=RUN/("diagnostic-four" if provider=="coreml" else "diagnostic-cpu-four")
    D.mkdir(exist_ok=True)
    classes=RUN/"classes"
    cp=os.pathsep.join(map(str,(classes,BOOT/"classes",BOOT/"lib/*")))
    gate=D/"start"
    if gate.exists():raise RuntimeError("Diagnostic output already exists")
    args=[JDK/"bin/java","-Xms512m","-Xmx4g","-Dbench.provider="+provider,"-Dbench.profile="+str(D/"ort"),
          "-Dbench.four=true","-Dbench.diagSeconds=26","-Dbench.planCache="+str(D/"model-cache"),
          "-Dbench.gate="+str(gate),"-cp",cp,"io.github.kimgt0128.papershelf.index.EmbedTrial",str(SHARDS),"diagnostic"]
    with (D/"process.log").open("w") as log:
        proc=subprocess.Popen(args,cwd=ROOT,stdout=log,stderr=subprocess.STDOUT)
        try:
            for _ in range(400):
                m=re.search(r"DIAG_READY pid=(\d+)",(D/"process.log").read_text(errors="replace"))
                if m:break
                if proc.poll() is not None:raise RuntimeError("Diagnostic model startup")
                time.sleep(.4)
            else:raise TimeoutError("Diagnostic setup")
            with (D/"record.log").open("w") as log:
                capture=subprocess.Popen([XC,"record","--template","Metal System Trace","--instrument","Core ML","--attach",m[1],
                                          "--time-limit","18s","--no-prompt","--output",D/"run.trace"],stdout=log,stderr=subprocess.STDOUT)
                time.sleep(3)
                gate.touch()
                print("Diagnostic PID",m[1],flush=True)
                if capture.wait(timeout=240):raise RuntimeError("Instrument recording")
            if proc.wait(timeout=150):raise RuntimeError("Diagnostic inference")
        finally:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=30)
    subprocess.run([XC,"export","--input",D/"run.trace","--toc","--output",D/"toc.xml"],check=True)
    for schema,file in [("metal-gpu-intervals","gpu-intervals"),("metal-application-command-buffer-submissions","submissions")]:
        subprocess.run([XC,"export","--input",D/"run.trace","--xpath",f'/trace-toc/run/data/table[@schema="{schema}"]',
                        "--output",D/(file+".xml")],check=True)
    models=sorted((D/"model-cache").rglob("*.mlmodelc"))
    print("Cached plans",len(models),flush=True)
    if models:
        with (D/"plan.csv").open("w") as out:
            subprocess.run([D/"plan",*models],stdout=out,check=True)

if __name__=="__main__":run(sys.argv[1] if len(sys.argv)>1 else "coreml")
