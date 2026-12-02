"""Export the individual Java target traces, once; retain raw inputs for re-analysis."""
import json
import subprocess
import time
from prepare import RUN
from run import XC
from analyze import primary,state_metrics

def export(root):
    target=root/"system"
    while not ((target/"capture.json").exists() and (root/"result.json").exists()):time.sleep(2)
    if json.loads((target/"capture.json").read_text())["exitCode"]:raise RuntimeError(str(target))
    primary(root)
    for key,schema in [("anchors","os-signpost"),("profile","time-profile"),("states","thread-state")]:
        final=target/(key+".xml")
        if final.exists():continue
        part=target/(key+".tmp")
        xpath='/trace-toc/run/data/table[@schema="'+schema+'"]'
        if key=="anchors":xpath+='[@category="PointsOfInterest"]'
        subprocess.run([XC,"export","--input",target/"cpu.trace","--xpath",xpath,"--output",part],check=True)
        part.rename(final)
        print(root.name,key,final.stat().st_size,flush=True)
    state_metrics(root,target)
    print(root.name,"validated scheduler coverage",flush=True)

if __name__=="__main__":
    import sys
    for w in (sys.argv[1:] or ["4","8","1","16","2"]):
        export(RUN/("r1-w"+w))
