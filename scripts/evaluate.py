"""Compare retrieval modes on version-pinned questions and save a local report."""
import argparse
import csv
import html
import json
import math
from pathlib import Path
from statistics import mean
from urllib.request import Request, urlopen


def search(base, item, mode, index, global_scope):
    fields = ("question",) if global_scope else ("question", "paperId", "version")
    body = {k: item[k] for k in fields}
    request = Request(base.rstrip("/") + "/search", json.dumps(dict(body, mode=mode, index=index)).encode(),
                      {"Content-Type": "application/json"})
    with urlopen(request, timeout=90) as response:
        return json.load(response)


def matches(hit, group, item):
    return any(hit["paperId"] == item["paperId"] and hit["version"] == item["version"]
               and hit["paragraphId"] == ref["paragraphId"] and ref["quote"] in hit["text"]
               for ref in group)


def score(hits, item):
    first = [next((rank for rank, hit in enumerate(hits, 1) if matches(hit, group, item)), 0)
             for group in item["evidence"]]
    top = sorted(set(rank for rank in first if 0 < rank <= 5))
    return (sum(0 < rank <= 5 for rank in first) / len(first),
            1 / top[0] if top else 0,
            mean(i / rank for i, rank in enumerate(top, 1)) if top else 0,
            first)


def evaluate(args):
    questions = json.loads(args.gold.read_text())
    if not questions or args.repeat < 1 or any(not q["evidence"] for q in questions):
        raise ValueError("Provide answerable questions and at least one repetition")
    args.out.mkdir(parents=True, exist_ok=False)
    rows = []
    with (args.out / "queries.jsonl").open("w") as log:
        for item in questions:
            for mode in ("VECTOR", "HYBRID"):
                search(args.base, item, mode, args.index, args.global_search)
            for run in range(args.repeat):
                modes = ("VECTOR", "HYBRID") if run % 2 == 0 else ("HYBRID", "VECTOR")
                for mode in modes:
                    result = search(args.base, item, mode, args.index, args.global_search)
                    recall, mrr, precision, ranks = score(result["candidates"], item)
                    rows.append((mode, recall, mrr, precision, result["elapsedMs"], result.get("exactFallback", False)))
                    log.write(json.dumps(dict(question=item, mode=mode, index=args.index,
                                              scope="global" if args.global_search else "pinned", run=run + 1,
                                              evidenceRanks=ranks, result=result)) + "\n")
                    log.flush()
    header = ["방식", "인덱스", "범위", "질문 수", "요청 수", "Recall@5", "MRR@5", "Context Precision@5",
              "검색 p95 (ms)", "정확 검색 보완 횟수"]
    summary = []
    for mode in ("VECTOR", "HYBRID"):
        values = [row for row in rows if row[0] == mode]
        latencies = sorted(row[4] for row in values)
        summary.append([mode, args.index, "global" if args.global_search else "pinned", len(questions), len(values),
                        *(round(mean(row[i] for row in values), 3) for i in (1, 2, 3)),
                        round(latencies[math.ceil(0.95 * len(latencies)) - 1], 2), sum(row[5] for row in values)])
    with (args.out / "summary.csv").open("w", newline="") as csvfile:
        csv.writer(csvfile).writerows([header, *summary])
    table = "".join("<tr>" + "".join(f"<td>{html.escape(str(v))}</td>" for v in row) + "</tr>"
                    for row in [header, *summary])
    (args.out / "report.html").write_text(
        '<!doctype html><html lang="ko"><meta charset="utf-8"><title>검색 측정 결과</title>'
        '<style>body{font:16px Gulim,sans-serif;margin:3rem}td{padding:.6em;text-align:right}'
        'tr:first-child{font-weight:bold}</style><h1>검색 측정 결과</h1><table>' + table + '</table></html>')


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", default="http://localhost:8080")
    parser.add_argument("--gold", type=Path, default=Path("evaluation/demo.json"))
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--repeat", type=int, default=5)
    parser.add_argument("--index", choices=("EXACT", "HNSW"), default="EXACT")
    parser.add_argument("--global-search", action="store_true", help="Search all indexed papers for each question")
    evaluate(parser.parse_args())
