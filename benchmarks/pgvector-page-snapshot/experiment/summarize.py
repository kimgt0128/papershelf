"""Check all native runs and write tables that can be published without local paths."""
import argparse
import csv
import json
from pathlib import Path
import statistics


def write_csv(path, records):
    with path.open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(records[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(records)


def read(path):
    return json.loads(path.read_text())


def collect(src, expected_order):
    settings = read(src / "settings.json")
    assert settings["order"] == expected_order
    assert (settings["m"], settings["efConstruction"], settings["efSearch"]) == (16, 64, 64)
    records, config = [], None
    for slot, code in enumerate(expected_order, 1):
        variant = "upstream" if code == "A" else "snapshot"
        folder = src / f"run{slot:02d}-{variant}"
        result = read(folder / "result.json")
        assert (result["slot"], result["variant"], result["image"]) == (slot, variant, settings["images"][code])
        if config is None:
            config = result["pgSettings"]
        assert result["pgSettings"] == config
        index = result["physicalIndex"]
        assert index["heapRows"] == index["indexedHeapRows"] == 11264 and index["mismatches"] == 0
        assert (index["m"], index["efConstruction"], index["dimensions"]) == (16, 64, 384)
        assert result["indexBytes"] > result["indexEmptyBytes"]
        data, stages, recall = result["data"], result["stages"], result["recall"]
        assert (data["papers"], data["tickets"], data["remaining"], data["vectors"]) == (100, 100, 0, 11264)
        assert (stages["chunks"], stages["model_calls"], stages["padding_slots"]) == (11264, 749, 221224)
        assert recall["queries"] == 64 and recall["count"] == recall["uniqueNeighbors"] == 640
        jvm = result["jvm"]
        assert jvm["status"] == "ok" and (folder/"jvm.csv").exists()
        row = dict(slot=slot, pair=result["pair"], variant=variant, elapsedMs=result["elapsedMs"],
                   vectorsPerSecond=result["vectorsPerSecond"], embeddingMsPerPaper=stages["embedding_ms"]/100,
                   jdbcMsPerPaper=stages["jdbc_batch_ms"]/100, serviceCpuMs=result["serviceCpuMs"],
                   dbCgroupCpuMs=result["pgCpuMs"], serviceCpuMsPerVector=result["serviceCpuMs"]/11264,
                   dbCpuMsPerVector=result["pgCpuMs"]/11264, dbMemoryStartMiB=result["pgBefore"]["memoryBytes"]/2**20,
                   dbMemoryEndMiB=result["pgAfter"]["memoryBytes"]/2**20,
                   heapPeakMiB=jvm["memory"]["heap_used_bytes"]["sampledPeak"]/2**20,
                   rssPeakMiB=jvm["memory"]["rss_bytes"]["sampledPeak"]/2**20,
                   gcYoungMs=jvm["gc"]["G1 Young Generation"]["collectionMsDelta"],
                   oldGcCount=jvm["gc"]["G1 Old Generation"]["countDelta"],
                   backoffs=stages["ticketBackoffs"], indexBytes=result["indexBytes"], indexedRows=index["indexedHeapRows"],
                   distinctGraphElements=index["elementCount"], hits=recall["hits"], recallAt10=recall["recallAt10"],
                   querySet=recall["fingerprint"], vectorMd5=data["vectorChecksum"], keyTextMd5=data["keyTextChecksum"],
                   vectorSoSha256=result["soSha256"], imageId=result["image"])
        if settings["diagnostic"]:
            counters = read(folder / "page-profile.json")
            assert result["pageProfile"] == counters["total"]
            for key in ("loads", "distance_calls", "acquire_ns", "held_ns"):
                row[key] = sum(sample[key] for sample in counters["samples"])
                assert row[key] == counters["total"][key] and row[key] > 0
            row["transactions"] = len(counters["samples"])
            assert row["transactions"] == 100
            row["heldNsPerLoad"] = row["held_ns"] / row["loads"]
            row["acquireNsPerLoad"] = row["acquire_ns"] / row["loads"]
        records.append(row)
    assert len({r["vectorSoSha256"] for r in records}) == 2
    for variant in ("upstream", "snapshot"):
        assert len({r["vectorSoSha256"] for r in records if r["variant"] == variant}) == 1
    return records, config


def score(records, name):
    groups = [[r[name] for r in records if r["variant"] == v] for v in ("upstream", "snapshot")]
    a, b = map(statistics.mean, groups)
    return dict(upstream=a, snapshot=b, delta=b-a, percent=100*(b/a-1) if a else None)


def summarize(root, output):
    timed, cfg = collect(root / "timing", "ABBABAABABBA")
    diag, diag_cfg = collect(root / "diag", "ABBA")
    settings = [read(root / mode / "settings.json") for mode in ("timing", "diag")]
    for field in ("jarSha256", "inputHashes", "host", "machine", "cores", "java", "workers", "window", "batch",
                  "chunk", "overlap", "modelDimensions", "onnxIntraOp", "m", "efConstruction", "efSearch"):
        assert settings[0][field] == settings[1][field]
    assert cfg == diag_cfg
    for field in ("vectorMd5", "keyTextMd5", "querySet"):
        assert len({r[field] for r in timed + diag}) == 1
    assert len({r["vectorSoSha256"] for r in timed + diag}) == 4
    output.mkdir(parents=True, exist_ok=True)
    write_csv(output / "timing.csv", timed)
    write_csv(output / "diagnostic.csv", diag)
    transactions = []
    for row in diag:
        folder = root / "diag" / f"run{row['slot']:02d}-{row['variant']}"
        for ordinal, sample in enumerate(read(folder / "page-profile.json")["samples"], 1):
            transactions.append(dict(slot=row["slot"], variant=row["variant"], logOrdinal=ordinal, **sample))
    write_csv(output / "diagnostic-transactions.csv", transactions)
    paired = []
    fields = ("elapsedMs", "jdbcMsPerPaper", "embeddingMsPerPaper", "serviceCpuMsPerVector", "dbCpuMsPerVector")
    for pair in range(1, 7):
        left, right = sorted((r for r in timed if r["pair"] == pair), key=lambda r: r["variant"] != "upstream")
        paired.append(dict(pair=pair, upstreamSlot=left["slot"], snapshotSlot=right["slot"],
                           **{name+"Delta":right[name]-left[name] for name in fields}))
    write_csv(output / "pairs.csv", paired)
    summary = {name: score(timed, name) for name in (*fields,"heapPeakMiB","rssPeakMiB","recallAt10")}
    a, b = [len(timed)//2 * 11264000 / sum(r["elapsedMs"] for r in timed if r["variant"] == v)
            for v in ("upstream", "snapshot")]
    summary["pooledVectorsPerSecond"] = dict(upstream=a, snapshot=b, delta=b-a, percent=100*(b/a-1))
    counters = {name:score(diag, name) for name in ("loads", "distance_calls", "held_ns", "acquire_ns")}
    for key, metric in (("pooledHeldNsPerLoad", "held_ns"), ("pooledAcquireNsPerLoad", "acquire_ns")):
        a, b = [sum(r[metric] for r in diag if r["variant"] == v) / sum(r["loads"] for r in diag if r["variant"] == v)
                for v in ("upstream", "snapshot")]
        counters[key] = dict(upstream=a, snapshot=b, delta=b-a, percent=100*(b/a-1))
    output_data = dict(timing=summary, diagnostic=counters,
                       fasterPairs=sum(p["elapsedMsDelta"]<0 for p in paired), pgSettings=cfg,
                       totalTimingRuns=len(timed), totalDiagnosticRuns=len(diag))
    (output / "summary.json").write_text(json.dumps(output_data, indent=2)+"\n")
    print(json.dumps(output_data, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    if not __debug__:
        raise SystemExit("Run without -O to verify all records")
    summarize(args.root, args.output)
