import csv
import json
import os
import re
from collections import Counter,defaultdict
from pathlib import Path
from statistics import mean
from lxml import etree
from measure import BASE,ROOT,RUN,write

OUT=RUN/"report"

def read(path):
    return json.loads(path.read_text())

def link(path):
    return os.path.relpath(path,OUT)

def save_csv(name,rows):
    with (OUT/name).open("w",encoding="utf-8-sig",newline="") as stream:
        w=csv.DictWriter(stream,fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)

def diagnostic(directory,workers):
    log=next(p for p in (directory/"process.log",directory/"coreml.log") if p.exists()).read_text()
    pid=int(re.search(r"DIAG_READY pid=(\d+)",log)[1])
    model=re.search(r"partitions supported by CoreML: (\d+) number of nodes in the graph: (\d+) number of nodes supported by CoreML: (\d+)",log)
    events=read(next(directory.glob("ort*.json")))
    ops=defaultdict(Counter)
    for e in events:
        a=e.get("args",{})
        if a.get("provider"):
            op=ops[a["provider"],a["op_name"]]
            op["executions"]+=1
            op["duration_us"]+=e["dur"]
    operations=[dict(workers=workers,provider=p,op=k,**v) for (p,k),v in sorted(ops.items())]
    xml=etree.parse(str(directory/"gpu-intervals.xml"))
    fields=[n.text for n in xml.xpath("//schema/col/mnemonic")]
    cache={e.get("id"):(e.get("fmt",""),e.text) for e in xml.iter() if e.get("id")}
    def val(row,col):
        e=row[fields.index(col)]
        return cache.get(e.get("ref") or e.get("id"),("",None))
    channels=Counter()
    spans=[]
    for row in xml.iter("row"):
        if f"({pid})" not in val(row,"process")[0] or val(row,"state")[0]!="Active":continue
        engine=val(row,"channel-name")[0];channels[engine]+=1
        if engine=="Compute":
            a=int(val(row,"start")[1]);spans.append((a,a+int(val(row,"duration")[1])))
    end=0
    active=0
    for a,b in sorted(spans):
        active+=max(0,b-max(a,end));end=max(end,b)
    toc=etree.parse(str(directory/("toc.xml" if workers==4 else "metal-toc.xml")))
    preferred=Counter();gpu_ops=Counter()
    if (directory/"plan.csv").exists():
        for row in csv.DictReader((directory/"plan.csv").open()):
            if row["operator"].lower() not in {"const","load_constant"}:
                preferred[row["preferredDevice"]]+=1
                if row["preferredDevice"]=="MLGPUComputeDevice":gpu_ops[row["operator"]]+=1
    fmt=re.search(r"CoreML:ModelFormat: (\w+)",log)[1] if model else "CPU"
    data=dict(workers=workers,modelFormat=fmt,pid=pid,partitions=int(model[1]) if model else 0,graphNodes=int(model[2]) if model else None,coremlNodes=int(model[3]) if model else 0,
              ortCalls=sum(e.get("name")=="model_run" for e in events),
              profiledEvents=dict(Counter({p:sum(v["executions"] for (pro,k),v in ops.items() if pro==p) for p,_ in ops})),
              traceSeconds=float(toc.findtext(".//info/summary/duration") or toc.xpath("//duration/text()")[0]),
              processGpuActiveRows=dict(channels),processComputeUnionMs=active/1e6,
              allProcessesGpuRows=len(xml.xpath("//row")),planNonConstantOps=dict(preferred),plannedGpuOps=dict(gpu_ops))
    for row in operations:row["modelFormat"]=fmt
    return data,operations

def generate():
    OUT.mkdir(exist_ok=True,parents=True)
    paths=sorted(RUN.glob("r[12]-*-*/result.json"))
    results = [read(path) for path in paths]
    series = {(r["repeat"], r["provider"], r["mode"]): r for r in results}
    paired = [i for i in (1, 2) if all((i, p, m) in series for p in ("cpu", "coreml") for m in ("service", "embed"))]
    if not paired:
        raise ValueError("No complete paired CPU and Core ML round")
    rows = [r for r in results if r["repeat"] in paired]
    if not all(r["papers"] == 300 and r["vectors"] == 32881 and r["seconds"] > 0 for r in rows):
        raise ValueError("Workloads differ")
    save_csv("trials.csv", [dict(trial=r["trial"], vectors=r["vectors"], seconds=r["seconds"],
                                 vectorsPerSecond=r["vectors"]/r["seconds"]) for r in rows])
    rates, service_times = {}, {}
    for provider in ("cpu", "coreml"):
        embed = [series[n, provider, "embed"] for n in paired]
        rates[provider] = sum(r["vectors"] for r in embed) / sum(r["seconds"] for r in embed)
        service_times[provider] = mean(series[n, provider, "service"]["seconds"] * 1000 for n in paired)
    lines = ["# MiniLM CPU와 Core ML 비교", "", f"동일한 300편으로 완료한 짝 {len(paired)}회, 4워커, 32,881개 벡터.", "",
             "| 지표 | CPU | Core ML | CPU 대비 |", "|---|---:|---:|---:|"]
    for label, values in (("임베딩 단독 처리량 (벡터/초)", rates), ("서비스 전체 적재 (ms)", service_times)):
        cpu, coreml = values["cpu"], values["coreml"]
        lines.append(f"| {label} | {cpu:,.2f} | {coreml:,.2f} | {(coreml/cpu-1)*100:+.2f}% |")
    devices, operations = [], []
    for folder, workers in (("diagnostic",1), ("diagnostic-four",4)):
        if (RUN/folder/"gpu-intervals.xml").is_file():
            summary, ops = diagnostic(RUN/folder, workers)
            devices.append(summary)
            operations.extend(ops)
            lines.extend(["", f"{workers}워커 {summary['modelFormat']} 진단에서 {summary['traceSeconds']:.2f}초 동안 해당 Java 프로세스의 "
                          f"GPU Compute 실행 구간은 {summary['processComputeUnionMs']:.3f}ms였다."])
    if devices:
        write(OUT/"device.json", devices)
        save_csv("operations.csv", operations)
    (OUT/"report.md").write_text("\n".join(lines)+"\n")
    print(OUT/"report.md")


if __name__ == "__main__":
    generate()
