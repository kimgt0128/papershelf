from collections import Counter,defaultdict
from datetime import datetime
import json
import re
import subprocess
import sys
from analyze import spans,intervals,overlap,iter_rows,anchors
from prepare import JDK
from pathlib import Path

def stacks(root,t):
    info=json.loads((root/"result.json").read_text())
    sh,lo,hi,_,_=anchors(t/"anchors.xml")
    starts=defaultdict(list)
    for _,kind,tid,_,recs in spans(root):
        if kind=="vectors":
            starts[tid].extend((a-sh,b-sh) for stage,a,b,c in recs if stage=="onnx" and a-sh<hi and b-sh>lo)
    windows={tid:intervals(v) for tid,v in starts.items() if v}
    union=intervals(v for xs in starts.values() for v in xs)
    threads={};symbols={};bins={};traces={};times={}
    helpers=set(info["sessionThreadIds"])
    counts=defaultdict(Counter);kernel=defaultdict(Counter);seen=Counter();onnxids=set();libraries=defaultdict(Counter)
    for row in iter_rows(t/"profile.xml"):
        tm,thread=row[0],row[1]
        if tm.get("id"):times[tm.get("id")]=int(tm.text)
        at=times[tm.get("id") or tm.get("ref")]
        if thread.get("id"):
            tid=re.search(r"\(0x([0-9a-fA-F]+)\)",thread.get("fmt",""))
            threads[thread.get("id")]=int(tid[1],16) if tid else int(thread.findtext("tid","0"))
        tid=threads[thread.get("id") or thread.get("ref")]
        bt=row[-1]
        if bt.tag not in ("backtrace","tagged-backtrace"):continue
        if bt.get("id"):
            frames=[]
            for f in bt.iter("frame"):
                if f.get("id"):
                    b=f.find("binary")
                    if b is not None and b.get("id"):bins[b.get("id")]=b.get("name","")
                    lib=bins.get(b.get("ref") or b.get("id"),"") if b is not None else ""
                    symbols[f.get("id")]=(f.get("name",""),lib)
                frames.append(symbols[f.get("ref") or f.get("id")])
            names=[x[0] for x in frames]
            libnames=[x[1] for x in frames]
            leaf=names[0] if names else "unknown"
            top=" ".join(names[:3])
            if re.search(r"(?:__ulock_wait|os_unfair_lock_lock|pthread_mutex_lock|pthread_rwlock|std::.*mutex::lock)",top,re.I):category="lock"
            elif re.search(r"(?:SpinWait|SpinPause|SpinLoop|YieldProcessor)",top,re.I):category="spin"
            elif re.search(r"(?:Mlas\w*gemm|[sd]gemm|cblas_\w*gemm|matmul.*kernel|gemm.*kernel)", " ".join(names[:7]),re.I):category="matrix"
            else:category="other"
            traces[bt.get("id")]=(category,leaf,any("onnxruntime" in x for x in libnames),libnames[0] if libnames else "")
        item=traces.get(bt.get("ref") or bt.get("id"))
        if not item or not lo<=at<=hi:continue
        if tid in helpers and overlap(at,at+1,union):group="helper"
        elif tid in windows and overlap(at,at+1,windows[tid]):group="caller"
        else:continue
        category,leaf,onnx,lib=item
        counts[group][category]+=1;kernel[group][leaf]+=1;libraries[group][lib]+=1
        if tid in helpers:
            seen[tid]+=1
            if onnx:onnxids.add(tid)
    result=dict(counts={k:dict(v) for k,v in counts.items()},topLeaves={k:v.most_common(12) for k,v in kernel.items()},
                leafLibraries={k:v.most_common(8) for k,v in libraries.items()},
                helperSampledTids=sorted(seen),helperOnnxStackTids=sorted(onnxids))
    if not counts["helper"] or not counts["caller"]:raise ValueError("Missing time-profile samples")
    (t/"profile-summary.json").write_text(json.dumps(result,indent=2))
    return result

def locks(root,t):
    outfile=t/"locks-summary.json"
    events=json.loads(subprocess.check_output([JDK/"bin/jfr","print","--json","--stack-depth","16","--events",
                    "jdk.JavaMonitorEnter,jdk.ThreadPark",t/"locks.jfr"]))["recording"]["events"]
    counts=Counter();totals=Counter();tops=Counter()
    for ev in events:
        v=ev["values"];thread=v.get("eventThread") or {}
        if not (thread.get("javaName") or "").startswith("ingest-"):continue
        dur=float(v["duration"][2:-1]);tag=ev["type"]
        counts[tag]+=1;totals[tag]+=dur
        frames=(v.get("stackTrace") or {}).get("frames") or []
        names=[fr["method"]["type"]["name"]+"."+fr["method"]["name"] for fr in frames]
        embed=any("TransformersEmbeddingModel" in s or "PassageVectorWriter.embedWindow" in s for s in names)
        if embed:
            counts[tag+"_embed"]+=1;totals[tag+"_embed"]+=dur
        if names:tops[(tag,names[0])]+=1
    out={"events":dict(counts),"seconds":dict(totals),"thresholdMs":1,"top":[[list(k),n] for k,n in tops.most_common(8)]}
    outfile.write_text(json.dumps(out,indent=2));return out

if __name__=="__main__":
    for arg in sys.argv[1:]:
        t=Path(arg).resolve();r=t.parent if t.name=="system" else t
        print(t,stacks(r,t)["counts"],locks(r,t)["seconds"])
