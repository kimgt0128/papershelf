"""Collect the same bounded System Trace window during the middle of each real 300-paper trial."""
import json
import re
import subprocess
import time
from prepare import RUN,JDK
from run import XC

def observe(w, root=None):
    root=root or RUN/f"r1-w{w}"
    log=root/"service.log"
    while not log.exists():time.sleep(2)
    while True:
        raw=log.read_text(errors="replace")
        pid=re.search(r"with PID (\d+)",raw)
        count=len(re.findall(r"^STAGES \S+ vectors ",raw,re.M))-1
        if pid and count>=120:break
        if (root/"result.json").exists():raise RuntimeError(f"Late to trace w{w}")
        time.sleep(.5)
    pid=pid.group(1)
    target=root/"system"
    target.mkdir(exist_ok=True)
    trace=target/"cpu.trace"
    if trace.exists():raise RuntimeError("Existing trace "+str(trace))
    begin=time.time()
    print("TRACE",w,pid,count,flush=True)
    jfr=subprocess.run([JDK/"bin/jcmd",pid,"JFR.start","name=mid","settings=profile",
                        "jdk.JavaMonitorEnter#threshold=1ms","jdk.ThreadPark#threshold=1ms","duration=22s",
                        "filename="+str(target/"locks.jfr")],capture_output=True,text=True)
    (target/"jfr-start.txt").write_text(jfr.stdout+jfr.stderr)
    with (target/"trace.log").open("w") as out:
        result=subprocess.run([XC,"record","--template","System Trace","--attach",pid,"--time-limit","12s",
                               "--no-prompt","--output",trace],stdout=out,stderr=subprocess.STDOUT)
    (target/"capture.json").write_text(json.dumps(dict(workers=w,pid=int(pid),papersAtRequest=count,wallRequest=begin,
                                                   exitCode=result.returncode,jfrExit=jfr.returncode)))
    if result.returncode:raise RuntimeError(str(target))
    print("SAVED",w,flush=True)

if __name__=="__main__":
    for w in [4,8,1,16,2]:observe(w)
