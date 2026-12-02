from collections import Counter, defaultdict
from bisect import bisect_right
import csv
import json
from pathlib import Path
import re
import statistics as st
from lxml import etree as ET

from prepare import RUN, BASE

def spans(root):
    for line in (root/"spans.txt").open():
        _,paper,kind,tid,blocked,*fields=line.split()
        records=[]
        for field in fields:
            stage,a,b,cpu=field.split(",")
            records.append((stage,int(a),int(b),int(cpu)))
        yield paper,kind,int(tid),int(blocked),records

def primary(root):
    d=json.loads((root/"result.json").read_text())
    rows={}
    tids=set()
    for paper,kind,tid,blocked,records in spans(root):
        row=rows.setdefault(paper,Counter())
        row[kind+"_monitor_ms"]+=blocked
        tids.add(tid)
        for stage,a,b,cpu in records:
            if kind=="metadata":stage="metadata_"+stage
            assert b>=a and cpu>=0
            row[stage]+=(b-a)/1e9
            row[stage+"_cpu"]+=cpu/1e9
            row[stage+"_n"]+=1
    expected=json.loads((BASE/"validation.json").read_text())
    assert len(rows)==d["papers"] and all(row["commit_n"]==row["metadata_commit_n"]==1 for row in rows.values())
    assert all(r["onnx_n"]==r["model_n"]==r["output_n"]==r["input_n"]==r["insert_n"] for r in rows.values())
    assert all(r["model"] <= r["window"]+.001 and r["input"]+r["onnx"]+r["output"]<=r["model"]+.001 for r in rows.values())
    if d["papers"]==300:
        assert set(rows)==set((BASE/"corpus-300/manifest.txt").read_text().splitlines()) and d["vectorsChecksum"]==expected["vectorsChecksum"]
        baseline_run=json.loads((BASE/"measured/r1-w4.json").read_text())
        assert d["paragraphs"]==baseline_run["paragraphs"] and d["vectors"]==d["distinctKeys"]==expected["chunks"]
    sums=sum(rows.values(),Counter())
    for k in ("vectors_monitor_ms","metadata_monitor_ms"):sums.setdefault(k,0)
    p95={k:sorted(r[k] for r in rows.values())[(95*len(rows)+99)//100-1] for k in sums}
    fields=sorted(sums)
    with (root/"paper-seconds.csv").open("w") as stream:
        writer=csv.writer(stream);writer.writerow(["paper",*fields])
        for key,r in sorted(rows.items()):writer.writerow([key,*[r[f] for f in fields]])
    samples=d["samples"]
    pending=[s["hikaricp.connections.pending"] for s in samples if "hikaricp.connections.pending" in s]
    helper=sum(d["sessionThreadCpuSeconds"].values())
    summary=dict(workers=d["workers"],elapsed=d["elapsed"],throughput=d["vectors"]/d["elapsed"],
                 papers=d["papers"],vectors=d["vectors"],checksum=d["vectorsChecksum"],sums=dict(sums),p95=p95,
                 helperCpu=helper,processCpu=d["processCpuSeconds"],helperCount=len(d["sessionThreadIds"]),
                 helperMeasured=len(d["sessionThreadCpuSeconds"]),javaWorkerTids=sorted(tids),
                 poolWaitSamples=sum(x>0 for x in pending),poolSamples=len(pending),poolPeak=max(pending,default=None))
    (root/"metrics.json").write_text(json.dumps(summary,indent=2))
    return summary

def intervals(items):
    merged=[]
    for a,b in sorted(items):
        if merged and a<=merged[-1][1]:merged[-1]=(merged[-1][0],max(merged[-1][1],b))
        else:merged.append((a,b))
    return ([x[1] for x in merged],merged)

def overlap(a,b,group):
    ends,items=group
    i=bisect_right(ends,a)
    n=0
    while i<len(items) and items[i][0]<b:
        left,right=items[i];n+=max(0,min(right,b)-max(left,a));i+=1
    return n

def iter_rows(path):
    for _,row in ET.iterparse(str(path),events=("end",),tag="row",huge_tree=True):
        yield row
        row.clear()
        parent=row.getparent()
        while row.getprevious() is not None:del parent[0]

def anchors(path):
    offsets=[];times=[]
    cache={}
    for r in iter_rows(path):
        for e in r:
            if e.get("id"):cache[e.get("id")]=e.text or e.get("fmt","")
        def val(e):return cache[e.get("ref") or e.get("id")]
        if val(r[6])!="StageClock":continue
        time=int(val(r[0]))
        message=r.find("os-log-metadata")
        match=re.search(r"nano=([0-9,]+)",val(message))
        offsets.append(int(match[1].replace(",",""))-time);times.append(time)
    if len(times)<3:raise ValueError("Too few clock anchors")
    return int(st.median(offsets)),min(times),max(times),max(offsets)-min(offsets),len(times)

def state_metrics(root,target,complete_only=False):
    d=json.loads((root/"result.json").read_text())
    shift,begin,end,jitter,num=anchors(target/"anchors.xml")
    bytid=defaultdict(lambda:defaultdict(list))
    complete_count=Counter()
    for _,kind,tid,_,records in spans(root):
        for stage,a,b,_ in records:
            if kind=="metadata":stage="metadata_"+stage
            if b<=begin+shift or a>=end+shift:continue
            if complete_only and not (a>=begin+shift and b<=end+shift):continue
            bytid[tid][stage].append((max(a-shift,begin),min(b-shift,end)))
            if complete_only:complete_count[stage]+=1
    groups={tid:{stage:intervals(v) for stage,v in stages.items()} for tid,stages in bytid.items()}
    onnx=intervals(x for stages in bytid.values() for x in stages["onnx"])
    helper=set(d["sessionThreadIds"])
    totals=defaultdict(Counter);helper_covered=Counter()
    if complete_only and end-begin<5_000_000_000:raise ValueError("Trace is shorter than five seconds")
    mid=(begin+end)//2
    fixed_start,fixed_end=mid-2_500_000_000,mid+2_500_000_000
    values={};threads={};states={}
    visited=0
    for r in iter_rows(target/"states.xml"):
        # Thread and state definitions may first appear in wakeup narratives, then be referenced in later rows.
        for e in r.iter("thread"):
            if e.get("id"):
                tid=re.search(r"\(0x([a-fA-F0-9]+)\)",e.get("fmt",""))
                if tid:threads[e.get("id")]=int(tid[1],16)
                elif e.find("tid") is not None and e.find("tid").text:threads[e.get("id")]=int(e.find("tid").text)
        for e in r.iter("thread-state"):
            if e.get("id"):states[e.get("id")]=e.text or e.get("fmt","")
        for e in (r[0],r[3]):
            if e.get("id"):values[e.get("id")]=int(e.text)
        def get(e,cache):return cache[e.get("id") or e.get("ref")]
        tid=threads.get(r[1].get("ref") or r[1].get("id"))
        if tid not in groups and tid not in helper:continue
        a=get(r[0],values);b=min(end,a+get(r[3],values));a=max(begin,a)
        if b<=a:continue
        state=get(r[2],states);visited+=1
        if tid in helper:
            totals["helper_all"][state]+=b-a;helper_covered[str(tid)]+=b-a
            totals["helper_onnx"][state]+=overlap(a,b,onnx)
            if complete_only:totals["helper_fixed_5s"][state]+=max(0,min(b,fixed_end)-max(a,fixed_start))
        for stage,windows in groups.get(tid,{}).items():
            totals[stage][state]+=overlap(a,b,windows)
    coverage={stage:sum(b-a for stages in groups.values() for a,b in stages.get(stage,([],[]))[1])
              for stage in {s for stages in groups.values() for s in stages}}
    coverage["helper_all"]=len(helper)*(end-begin)
    coverage["helper_onnx"]=len(helper)*sum(b-a for a,b in onnx[1])
    if complete_only:coverage["helper_fixed_5s"]=len(helper)*5_000_000_000
    observed_fraction={}
    for stage,n in coverage.items():
        observed=sum(totals[stage].values())
        if not n:continue
        observed_fraction[stage]=observed/n
        if observed>n+max(10_000,int(n*.001)):
            raise ValueError(f"Overlapping scheduler intervals {stage} {observed}/{n}")
        if stage in ("onnx","helper_onnx") and observed/n<.95:
            raise ValueError(f"Insufficient ONNX scheduler coverage {stage} {observed}/{n}")
        if n>observed:
            totals[stage]["Unobserved"]=n-observed
    result=dict(anchors=num,offsetNs=shift,anchorSpreadUs=jitter/1000,startNs=begin,endNs=end,
                duration=(end-begin)/1e9,coveredStateRows=visited,observedFraction=observed_fraction,
                seconds={k:{s:n/1e9 for s,n in v.items()} for k,v in totals.items()},
                helperCoverageSeconds={tid:n/1e9 for tid,n in helper_covered.items()})
    if complete_only:result["completeCalls"]=dict(complete_count)
    (target/("complete-calls.json" if complete_only else "scheduler.json")).write_text(json.dumps(result,indent=2))
    return result

if __name__=="__main__":
    import sys
    for path in sys.argv[1:]:
        r=Path(path).resolve()
        if r.name=="system":print(state_metrics(r.parent,r)["duration"])
        else:
            print(primary(r)["elapsed"])
            if (r/"states.xml").exists():print(state_metrics(r,r)["duration"])
