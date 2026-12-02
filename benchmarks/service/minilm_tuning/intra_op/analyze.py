"""Verify each trial against its HTTP result, raw stage logs and JMX samples, then pool rates."""
import argparse
import csv
import importlib.util
import json
from pathlib import Path
from statistics import mean, median, stdev

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from layout import PACKAGE, INTRA_OUTPUT, TOKEN_OUTPUT

spec = importlib.util.spec_from_file_location("original_analysis", PACKAGE/"token_sort/analyze.py")
baseline = importlib.util.module_from_spec(spec)
spec.loader.exec_module(baseline)

def read(path):
    return json.loads(path.read_text())

def run(output=INTRA_OUTPUT):
    settings = read(output/"settings.json")
    previous = read(TOKEN_OUTPUT/"run10-w8-tokens/result.json")
    labels = settings["trialOrder"]
    assert len(labels) == 12 and labels.count("default") == labels.count("intra4") == 6
    trials = []
    for seq, mode in enumerate(labels,1):
        folder = output/f"run{seq:02d}-{mode}"
        result = read(folder/"result.json")
        r = baseline.summarize_trial(folder)
        r.update(pair=result["pair"],intraOp=result["intraOp"],runtimeOptions=result["runtimeOptions"],
                 runnableOffCpuMs=result["darwinProcess"]["runnableOffCpuMs"],
                 backoffScheduledMs=sum(result["backoffDelaysMs"]))
        assert r["pair"] == (seq+1)//2 and r["intraOp"] == mode
        assert r["workers"] == 8 and r["sortBy"] == "TOKENS" and r["hnswValid"] and r["matchesMaskReplay"]
        assert (r["inputTokens"],r["paddingSlots"],r["modelInputSlots"],r["modelCalls"]) == (1080501,221224,1301725,749)
        assert r["keyTextChecksum"] == previous["keyTextChecksum"]
        for key in ("profile","paragraphs","vectors"):
            assert result[key] == previous[key]
        if mode == "default":
            assert result["vectorChecksum"] == previous["vectorChecksum"]
        assert read(folder/"http.json")["elapsedMs"] == result["elapsedMs"]
        assert r["runtimeOptions"]["setterCalled"] == (mode == "intra4")
        r["newNativeThreads"] = r["runtimeOptions"]["newNativeThreads"]
        trials.append(r)
    groups = {}
    for mode in ("default","intra4"):
        group = [t for t in trials if t["intraOp"] == mode]
        g = baseline.summarize_group(group)
        g["intraOp"] = mode
        off = [t["runnableOffCpuMs"] for t in group if t["runnableOffCpuMs"] is not None]
        g["runnableOffCpuMs"] = mean(off) if len(off) == len(group) else None
        g["newNativeThreads"] = [t["newNativeThreads"] for t in group]
        g["backoffScheduledMs"] = mean(t["backoffScheduledMs"] for t in group)
        g["medianElapsedMs"] = median(t["elapsedMs"] for t in group)
        g["sdElapsedMs"] = stdev(t["elapsedMs"] for t in group)
        groups[mode] = g

    def changes(a,b):
        d = baseline.differences(a,b)
        for k in ("runnableOffCpuMs","claimBackoffs","backoffScheduledMs"):
            v,w = a[k],b[k]
            d[k] = dict(absolute=w-v,percent=(w/v-1)*100 if v else None) if v is not None and w is not None else None
        return d

    paired = {}
    for i in range(1,7):
        pair = {r["intraOp"]:r for r in trials if r["pair"] == i}
        assert set(pair) == {"default","intra4"}
        paired[str(i)] = changes(pair["default"],pair["intra4"])
    hashes = sorted({t["checksum"] for t in trials})
    vec_pairs = read(output/"vector-comparisons.json")
    assert len(vec_pairs) == len(hashes)*(len(hashes)-1)//2
    assert all(p["matchingKeys"]==p["matchingTextHashes"]==11264 for p in vec_pairs)
    verify = dict(distinctVectorChecksums=hashes,matchingPaperAndChunkTextChecksums=1,
                  priorTokenBaselineMatchesDefault=True,coordinateIdenticalAllRuns=len(hashes)==1,
                  checksumDefinition="PostgreSQL MD5 over ordered chunk keys and pgvector embedding::text; compare float32 coordinates for different checksums.",
                  numericalComparisons=vec_pairs)
    data = dict(trials=trials,groups=groups,paired=paired,changes=changes(groups["default"],groups["intra4"]),
                verification=verify)
    (output/"summary.json").write_text(json.dumps(data,ensure_ascii=False,indent=2)+"\n")
    columns = ["trial","intraOp","pair","workers","elapsedMs","vectorsPerSecond","processCpuMsPerVector","meanCores",
               "runnableOffCpuMs","embeddingMsPerPaper","jdbcMsPerPaper","heapPeakMiB","rssPeakMiB",
               "newNativeThreads","claimBackoffs","backoffScheduledMs","checksum"]
    with (output/"trials.csv").open("w",newline="") as f:
        writer = csv.DictWriter(f,fieldnames=columns,extrasaction="ignore")
        writer.writeheader()
        writer.writerows(trials)
    print(json.dumps(data["changes"],indent=2))

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output",type=Path,nargs="?",default=INTRA_OUTPUT)
    run(parser.parse_args().output.resolve())
