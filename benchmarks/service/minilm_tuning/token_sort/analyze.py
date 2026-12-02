"""Check all service and probe samples; report pooled rates and means of individual run peaks."""
import csv
import json
from pathlib import Path
from statistics import mean

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from layout import TOKEN_OUTPUT

MIB = 1024 ** 2


def read(path):
    return json.loads(path.read_text())


def summarize_trial(folder):
    r = read(folder / "result.json")
    j = r["jvmMetrics"]
    with (folder / "jvm.csv").open() as f:
        rows = list(csv.DictReader(f))
    assert rows[0]["phase"] == "start" and rows[-1]["phase"] == "end"
    assert j["status"] == "ok" and j["sampleCount"] == len(rows)
    assert all(not s["error"] and not s["rss_error"] for s in rows)
    cpu = j["processCpu"]
    stamps = [int(s["target_uptime_ms"]) for s in rows]
    times = [int(s["process_cpu_ns"]) for s in rows]
    assert stamps == sorted(stamps) and times == sorted(times)
    assert cpu["deltaMs"] == (times[-1]-times[0])/1e6
    assert cpu["observedWallMs"] == stamps[-1]-stamps[0]
    with (folder / "service.log").open("rb") as stream:
        stream.seek(r["measuredLogStartByte"])
        events = [json.loads(line) for line in stream if line.startswith(b"{")]
    stages = [row for row in events if row.get("message") == "stage.completed" and row["stage"] == "index"]
    assert len(stages) == r["papers"] == 100
    assert r["completedTickets"] == 100 and r["remainingTickets"] == 0 and r["vectors"] == 11264
    stage_sum = sum(s["elapsed_ms"] for s in stages)
    result = dict(trial=r["trial"], window=r["windowSize"], elapsedMs=r["elapsedMs"],
                  vectorCount=r["vectors"], checksum=r["vectorChecksum"], cores=cpu["logicalCores"],
                  vectorsPerSecond=r["vectorsPerSecond"], indexSumMs=stage_sum,
                  embeddingSumMs=r["embeddingSumMs"], jdbcSumMs=r["jdbcBatchSumMs"],
                  embeddingMsPerPaper=r["embeddingSumMs"]/100, jdbcMsPerPaper=r["jdbcBatchSumMs"]/100,
                  embeddingIndexPct=100*r["embeddingSumMs"]/stage_sum, jdbcIndexPct=100*r["jdbcBatchSumMs"]/stage_sum,
                  processCpuMs=cpu["deltaMs"], sampledElapsedMs=cpu["observedWallMs"], sampleCount=len(rows),
                  meanCores=cpu["meanCores"], machineSharePct=cpu["machineSharePct"],
                  processCpuMsPerVector=cpu["deltaMs"]/r["vectors"], claimBackoffs=r["backoffCount"],
                  hnswValid=r["hnsw"]["valid"] and r["hnsw"]["ready"] and r["hnsw"]["method"] == "hnsw")
    for k, col in [("heap", "heap_used_bytes"), ("rss","rss_bytes"),("nonHeap","nonheap_used_bytes")]:
        samples = [int(s[col]) for s in rows]
        assert max(samples) == j["memory"][col]["sampledPeak"]
        for stat, val in [('Start', samples[0]),('Peak', max(samples)),('End',samples[-1])]:
            result[k+stat+"MiB"] = val/MIB
    result["gc"] = j["gc"]
    for key in ("workers","sortBy","pass","keyTextChecksum","inputTokens","modelInputSlots","paddingSlots","modelCalls","matchesMaskReplay"):
        result[key] = r[key]
    return result


def summarize_group(group):
    total = lambda key: sum(r[key] for r in group)
    fields = ["elapsedMs","processCpuMs","embeddingMsPerPaper","jdbcMsPerPaper",
              "heapPeakMiB","rssPeakMiB","nonHeapPeakMiB","claimBackoffs"]
    out = {k: total(k)/len(group) for k in fields}
    out.update(repetitions=len(group), window=group[0]["window"], vectorsPerSecond=total("vectorCount")*1000/total("elapsedMs"),
               meanCores=total("processCpuMs")/total("sampledElapsedMs"), processCpuMsPerVector=total("processCpuMs")/total("vectorCount"),
               embeddingIndexPct=100*total("embeddingSumMs")/total("indexSumMs"), jdbcIndexPct=100*total("jdbcSumMs")/total("indexSumMs"))
    out["machineSharePct"] = out["meanCores"]*100/group[0]["cores"]
    out["workers"],out["sortBy"]=group[0]["workers"],group[0]["sortBy"]
    out["minElapsedMs"],out["maxElapsedMs"]=min(x["elapsedMs"] for x in group),max(x["elapsedMs"] for x in group)
    out["meanGC"] = {c: {k: mean(r["gc"][c][k] for r in group) for k in group[0]["gc"][c]} for c in group[0]["gc"]}
    return out


def differences(a,b):
    return {k: dict(absolute=b[k]-a[k],percent=(b[k]/a[k]-1)*100 if a[k] else None) for k in
              ["elapsedMs","vectorsPerSecond","processCpuMs","meanCores","processCpuMsPerVector",
               "heapPeakMiB","rssPeakMiB","embeddingMsPerPaper","jdbcMsPerPaper"]}


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, nargs="?", default=TOKEN_OUTPUT)
    ROOT = parser.parse_args().output
    trials = [summarize_trial(p.parent) for p in sorted(ROOT.glob("run??-w*-*/result.json"))]
    assert len(trials)==16 and len({r["keyTextChecksum"] for r in trials})==1
    groups,paired,changes={},{},{}
    for w in [1,2,4,8]:
        for label,mode in [("chars","CHARACTERS"),("tokens","TOKENS")]:
            subset=[r for r in trials if r["workers"]==w and r["sortBy"]==mode]
            assert len(subset)==2 and len({r["pass"] for r in subset})==2
            groups[f"w{w}-{label}"] = summarize_group(subset)
        changes[str(w)] = differences(groups[f"w{w}-chars"],groups[f"w{w}-tokens"])
        for p in [1,2]:
            cases={r["sortBy"]:r for r in trials if r["workers"]==w and r["pass"]==p}
            paired[f"w{w}-pass{p}"]=differences(cases["CHARACTERS"],cases["TOKENS"])
    out = dict(lab="Lab 3",trials=trials,groups=groups,paired=paired,changes=changes)
    (ROOT/"summary.json").write_text(json.dumps(out,ensure_ascii=False,indent=2)+"\n")
    print(json.dumps({w:change["elapsedMs"] for w,change in changes.items()},ensure_ascii=False,indent=2))
