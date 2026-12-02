from collections import Counter, defaultdict
import csv
import json
import re
from pathlib import Path
from statistics import median

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from layout import DIAG_OUTPUT


def summarize(w):
    path=OUT/f"w{w}"
    result=json.loads((path/"result.json").read_text())
    tid_set=set()
    papers=defaultdict(Counter)
    intervals=[]
    nmeta=0
    for line in (path/"spans.txt").read_text().splitlines():
        _,key,kind,tid,blocked,*fields=line.split()
        paper=papers[key]
        tid_set.add(int(tid))
        paper[kind+"_java_monitor_blocked_ms"]+=int(blocked)
        if kind=="metadata": nmeta+=1
        for field in fields:
            stage,start,end,cpu=field.split(",")
            start,end,cpu=map(int,(start,end,cpu))
            assert end>=start and cpu>=0
            if stage=="onnx": intervals.extend(((start,1),(end,-1)))
            if kind=="metadata": stage="metadata_"+stage
            paper[stage+"_wall_ms"]+=(end-start)/1e6
            paper[stage+"_caller_cpu_ms"]+=cpu/1e6
            paper[stage+"_calls"]+=1
    assert nmeta==100 and len(papers)==100
    for paper in papers.values():
        assert paper["chunk_calls"]==paper["commit_calls"]==paper["metadata_commit_calls"]==1
        assert paper["model_calls"]==paper["onnx_calls"]==paper["input_calls"]==paper["output_calls"]==paper["insert_calls"]
        assert 0<=paper["onnx_wall_ms"]<=paper["model_wall_ms"]<=paper["window_wall_ms"]
        assert paper["input_wall_ms"]+paper["onnx_wall_ms"]+paper["output_wall_ms"]<=paper["model_wall_ms"]+1
    columns=sorted({k for row in papers.values() for k in row})
    with (path/"papers.csv").open("w", newline="") as f:
        writer=csv.DictWriter(f,fieldnames=["paper"]+columns)
        writer.writeheader()
        for key,row in sorted(papers.items()):
            writer.writerow(dict(paper=key,**{c:row[c] for c in columns}))
    spans=Counter()
    for row in papers.values(): spans.update(row)
    assert spans["model_calls"]==result["modelCalls"]
    stage_names=[k.removesuffix("_wall_ms") for k in columns if k.endswith("_wall_ms")]
    stage_stats={}
    for stage in stage_names:
        wall=spans[stage+"_wall_ms"]; cpu=spans[stage+"_caller_cpu_ms"]
        stage_stats[stage]=dict(calls=spans[stage+"_calls"],totalWallMs=wall,totalCallerCpuMs=cpu,
                                meanPaperWallMs=wall/100,meanPaperCallerCpuMs=cpu/100,
                                slotWallMs=wall/w,slotCallerCpuMs=cpu/w)
    # Union of caller session.run intervals; active may exceed 1 because the singleton session is shared.
    histogram=Counter()
    active=0
    prev=0
    for ns,step in sorted(intervals):
        if prev: histogram[active]+=(ns-prev)/1e6
        prev=ns;active+=step
    assert active==0
    union=sum(v for n,v in histogram.items() if n>0)
    span_total=sum(n*v for n,v in histogram.items())
    assert abs(span_total-spans["onnx_wall_ms"])<.01
    h0=result["helperStart"]; h1=result["helperEnd"]
    assert set(h0)==set(h1)
    helper={tid:h1[tid]["cpuMs"]-h0[tid]["cpuMs"] for tid in h0}
    assert set(map(int,helper)).isdisjoint(tid_set) and min(helper.values())>=0
    stacks={}
    sample_file=path/"native-stacks.txt"
    if sample_file.exists():
        sections=re.split(r"(?m)^    (\d+) Thread_(\d+)\b",sample_file.read_text(errors="replace"))
        for i in range(1,len(sections),3):
            samples,tid,section=sections[i:i+3]
            if tid in helper:
                stacks[tid]=dict(samples=int(samples),ortWorkerLoop="ThreadPoolTempl<onnxruntime::Env>::WorkerLoop" in section,
                    floatMatrixMultiply="MlasSgemmThreaded(" in section)
    r0,r1=result["rusageStart"],result["rusageEnd"]
    osd={key:r1[key]-r0[key] for key in ("userMs","systemMs","runnableIncludingRunningMs","perfClusterCpuMs",
                                         "cycles","instructions")}
    osd["onCpuMs"]=osd["userMs"]+osd["systemMs"]
    osd["runnableOffCpuMs"]=osd["runnableIncludingRunningMs"]-osd["onCpuMs"]
    assert abs(osd["onCpuMs"]-result["processCpuMs"])<1000
    if osd["runnableOffCpuMs"]<0:
        osd["runnableOffCpuMs"]=None
        osd["runnableCounterLimit"]="runnable increase was smaller than measured on-CPU time"
    pg0,pg1=result["dbStatsStart"],result["dbStatsEnd"]
    pg={k:pg1[k]-pg0[k] for k in ("sharedBlockReads","sharedBlockHits","tempBytes","deadlocks","tuplesInserted","walBytes")}
    pg["blockSize"]=pg1["blockSize"]
    pg["sharedHitPct"]=100*pg["sharedBlockHits"]/(pg["sharedBlockReads"]+pg["sharedBlockHits"])
    cg0,cg1=result["dbContainerStart"],result["dbContainerEnd"]
    if "usage_usec" in cg0["cpu"] and "usage_usec" in cg1["cpu"]:
        pg["containerCpuMs"]=(cg1["cpu"]["usage_usec"]-cg0["cpu"]["usage_usec"])/1000
        pg["containerMeanBusyCores"]=pg["containerCpuMs"]/result["elapsedMs"]
    if cg0["io"] and cg1["io"] and "unavailable" not in cg0["io"] and "unavailable" not in cg1["io"]:
        device_ids=set(cg0["io"])|set(cg1["io"])
        pg["cgroupIoByDevice"]={device:{k:cg1["io"].get(device,{}).get(k,0)-cg0["io"].get(device,{}).get(k,0)
            for k in set(cg0["io"].get(device,{}))|set(cg1["io"].get(device,{}))} for device in sorted(device_ids)}
    return dict(workers=w,papers=100,elapsedMs=result["elapsedMs"],processCpuMs=result["processCpuMs"],
                processMeanBusyCores=result["processCpuMs"]/result["elapsedMs"],darwinProcess=osd,postgres=pg,sessionCreatedThreadCount=len(helper),
                sessionCreatedThreadCpuMs=helper,sessionCreatedCpuSumMs=sum(helper.values()),sessionThreadStacks=stacks,javaWorkerIds=sorted(tid_set),
                javaMonitorBlockedAllPaperSectionsMs=spans["metadata_java_monitor_blocked_ms"]+spans["vectors_java_monitor_blocked_ms"],
                onnxWallUnionMs=union,meanConcurrentCallsWhenOnnxActive=span_total/union,
                peakConcurrentSessionCalls=max(n for n,v in histogram.items() if v>0),
                onnxConcurrencyWallMs=dict(sorted(histogram.items())),stages=stage_stats)

def main():
    data={str(w):summarize(w) for w in (4,8) if (OUT/f"w{w}/result.json").is_file()}
    (OUT/"summary.json").write_text(json.dumps(data,indent=2)+"\n")
    if len(data)==2:
        with (OUT/"stages-4-to-8.csv").open("w",newline="") as stream:
            fields=["stage","w4_per_paper_ms","w8_per_paper_ms","delta_per_paper_ms",
                    "w4_slot_ms","w8_slot_ms","delta_slot_ms","w4_caller_cpu_per_paper_ms","w8_caller_cpu_per_paper_ms"]
            writer=csv.writer(stream);writer.writerow(fields)
            for stage,a in data["4"]["stages"].items():
                b=data["8"]["stages"][stage]
                writer.writerow([stage,a["meanPaperWallMs"],b["meanPaperWallMs"],b["meanPaperWallMs"]-a["meanPaperWallMs"],
                                 a["slotWallMs"],b["slotWallMs"],b["slotWallMs"]-a["slotWallMs"],
                                 a["meanPaperCallerCpuMs"],b["meanPaperCallerCpuMs"]])

if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Summarize both diagnostic runs from their raw observations.")
    parser.add_argument("output", type=Path, nargs="?", default=DIAG_OUTPUT)
    OUT = parser.parse_args().output
    main()
