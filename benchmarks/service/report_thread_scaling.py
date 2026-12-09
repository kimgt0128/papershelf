"""Validate a single-run worker sweep and export its report and chart."""
import argparse
import csv
import hashlib
import json
from pathlib import Path


def read_csv(path):
    with path.open() as stream:
        return list(csv.DictReader(stream))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=Path)
    parser.add_argument("--image", type=Path, required=True)
    args = parser.parse_args()
    run = args.run.resolve()
    measured = run / "measured"
    settings = json.loads((measured / "settings.json").read_text())
    profile = read_csv(run / "token-profile.csv")
    rows = sorted(read_csv(measured / "trials.csv"), key=lambda row: int(row["workers"]))
    expected = sum(int(row["chunks"]) for row in profile)
    paper_count = settings["paperCount"]
    assert paper_count == len(profile) and paper_count > 0
    assert len({(row["paper_id"], row["version"]) for row in profile}) == paper_count
    assert all(int(row["body_tokens"]) > 0 and int(row["chunks"]) > 0 for row in profile)
    assert [int(row["workers"]) for row in rows] == [1, 2, 4, 8, 16]
    assert settings["repeats"] == 1 and expected > 0
    assert (settings["chunkTokens"], settings["overlap"], settings["dimensions"]) == (256, 64, 384)
    assert "USING hnsw (embedding vector_cosine_ops)" in settings["passageIndexes"]
    assert len({row["vectorsChecksum"] for row in rows}) == 1
    assert len({int(row["paragraphs"]) for row in rows}) == 1
    manifest = Path(settings["corpus"]) / "manifest.txt"
    assert hashlib.sha256(manifest.read_bytes()).hexdigest() == settings["manifestSha256"]
    assert {row["paper_id"] + "v" + row["version"] for row in profile} == set(manifest.read_text().splitlines())
    profiles = set()
    raw_results = {}
    for row in rows:
        workers = int(row["workers"])
        raw = json.loads((measured / f"r1-w{workers}.json").read_text())
        raw_results[workers] = raw
        assert row["completed"] == "True" and int(row["pollErrors"]) == 0
        assert raw["papers"] == raw["indexedPapers"] == paper_count
        assert raw["vectors"] == raw["distinctKeys"] == raw["indexedChunks"] == expected
        assert raw["paragraphs"] == sum(int(paper["paragraphs"]) for paper in profile)
        assert all(job["status"] == "COMPLETED" for job in raw["jobs"])
        assert len(raw["jobs"]) == settings["shardCount"]
        assert int(row["vectors"]) == expected and float(row["elapsedSeconds"]) > 0
        profiles.add(raw["profile"])
    assert len(profiles) == 1
    assert next(iter(profiles)).startswith("384/WINDOW/256/64/")
    totals = {key: sum(int(row[key]) for row in profile) for key in
              ["body_tokens", "chunks", "embedding_input_tokens", "padded_positions"]}
    mean_tokens = totals["body_tokens"] / paper_count
    times = [float(row["elapsedSeconds"]) for row in rows]
    workers = [int(row["workers"]) for row in rows]
    best = min(range(len(times)), key=times.__getitem__)
    reduction = (1 - times[best] / times[0]) * 100
    slower = [(workers[i - 1], workers[i], (times[i] / times[i - 1] - 1) * 100)
              for i in range(1, len(times)) if times[i] > times[i - 1]]
    validation = dict(papers=paper_count, successfulTrials=len(rows), jobsPerTrial=settings["shardCount"],
                      vectorsPerTrial=expected, actualMeanBodyTokens=mean_tokens, **totals,
                      manifestSha256=settings["manifestSha256"], vectorsChecksum=rows[0]["vectorsChecksum"],
                      profile=next(iter(profiles)), fastestObservedWorkers=workers[best],
                      fastestObservedSeconds=times[best], reductionFromOneWorkerPercent=reduction)
    (run / "validation.json").write_text(json.dumps(validation, indent=2) + "\n")
    table = ["| 워커 | 처리시간 | 1워커 대비 배속 | 논문/초 | 평균 JVM CPU | 최대 RSS |",
             "| ---: | ---: | ---: | ---: | ---: | ---: |"]
    for row, seconds in zip(rows, times):
        table.append(f"| {row['workers']} | {seconds:.2f}초 ({seconds / 60:.2f}분) | {times[0] / seconds:.2f}× | "
                     f"{paper_count / seconds:.2f} | {float(row['cpuMeanPercent']):.0f}% | {float(row['rssPeakMiB']):.0f}MiB |")
    increases = " / ".join(f"{before}→{after}워커 +{percent:.1f}%" for before, after, percent in slower)
    if not increases:
        increases = "측정한 인접 워커 수 사이에서 처리시간 증가는 관측되지 않았습니다."
    pending_16 = max((sample.get("hikaricp.connections.pending", 0)
                      for sample in raw_results[16]["resourceSamples"]), default=0)
    report = f"""# 논문 {paper_count:,}편 적재 스레드 비교

이번 실행에서 가장 짧은 처리시간은 **{workers[best]}워커 {times[best]:.2f}초**로, 1워커보다 **{reduction:.1f}% 단축**됐습니다.

{chr(10).join(table)}

처리시간 증가 구간: {increases}

각 조건을 1회씩 실행한 탐색 실험입니다. 이번 실행의 관측 결과이며, 반복 측정에 따른 변동이나 최적 워커 수를 확정하지 않습니다.

## 입력과 고정 설정

- 서로 다른 실제 arXiv 논문 {paper_count:,}편. manifest SHA-256 `{settings['manifestSha256']}`.
- 입력 선정 목록과 원문 연결은 `selection.json`에 기록했습니다. 이번 300편은 이미 수집한 1,000편 목록의 앞 300편입니다. 중단한 1,000편 적재 시도는 결과에 포함하지 않았습니다.
- 예상 본문 평균 8,000토큰, 실제 평균 **{mean_tokens:,.2f}토큰**. 원문을 잘라 길이를 맞추지 않았습니다.
- 본문 전체 {totals['body_tokens']:,}토큰. 청크 {expected:,}개, 임베딩 입력 {totals['embedding_input_tokens']:,}토큰(겹침·특수 토큰 포함), 패딩 포함 {totals['padded_positions']:,}개 위치.
- production `PaperHtmlParser` / tokenizer / `SectionAwareChunker`로 본문과 청크를 계산했습니다. 본문 토큰은 파싱한 문단을 줄바꿈으로 연결한 텍스트 기준입니다.
- WINDOW 청크 최대 256토큰, 오버랩 64, 로컬 all-MiniLM-L6-v2 384차원, 배치 16, 길이 정렬 윈도 4배치.
- 실제 PostgreSQL + pgvector HNSW에 삽입. 인덱스를 유지한 상태의 적재 시간입니다.
- 워커 수 외에는 {settings['shardCount']}개 고정 샤드, poll 100ms, Hikari 연결 풀 10개, JVM 힙 초기 512MiB/최대 4GiB를 유지했습니다.
- 실행 순서 1 → 4 → 16 → 2 → 8. 각 조건마다 JVM 기동·예열 후 실험 DB를 비웠습니다. OS 파일 캐시 초기화와 순서 교차 반복은 수행하지 않았습니다.
- 첫 HTTP 적재 요청 직전부터 모든 작업의 COMPLETED 관측까지 측정했습니다. JVM 기동·예열과 별도 토큰 집계는 시간에서 제외했습니다.
- CPU {settings['cpuCount']}코어 / 메모리 24GiB / Java 21.0.7 / PostgreSQL 17.11 / pgvector {settings['vectorExtension']}.
- 애플리케이션 커밋 `{settings['commit']}`, 실험 브랜치 `{settings['branch']}`.

## 완료 검증과 해석 범위

5회 모두 논문 {paper_count:,}편, 벡터 {expected:,}개, 중복 없는 벡터 키 {expected:,}개이며 작업이 전부 COMPLETED였습니다. 전체 벡터 체크섬과 인덱스 설정이 일치했고 상태 조회 오류는 0건이었습니다.

벡터 체크섬: `{rows[0]['vectorsChecksum']}`.

CPU 백분율은 프로세스 기준으로 100%가 코어 1개입니다. 여러 워커의 embedding/JDBC 누적 시간은 서로 겹치므로 전체 처리시간과 더하거나 동일하게 해석하지 않습니다.

16워커에서는 인덱싱 동시 실행이 최대 {raw_results[16]['maxOverlappingIndexCalls']}개, DB 연결을 기다린 스레드가 샘플 기준 최대 {pending_16:.0f}개로 관측됐습니다. 연결 풀 10개를 고정한 상태의 결과입니다. CPU 경쟁과 DB 대기의 영향을 각각 분리해서 측정하지는 않았습니다.

워커 수에 따른 전체 적재 처리시간을 측정했습니다. 검색 정확도·검색 지연은 측정하지 않았습니다. 이전 20편 결과는 오버랩 0이므로 이번 결과와의 차이를 논문 수 효과만으로 해석할 수 없습니다.

## 근거 파일

- `measured/trials.csv`: 실행별 처리시간·자원 측정
- `measured/r1-w*.json`, `measured/r1-w*.log`: 실제 작업 상태·DB 개수·벡터 체크섬·로그
- `measured/settings.json`: 입력/환경/고정 설정
- `token-profile.csv`, `validation.json`: 논문별 실제 토큰과 완료 검증
- `{Path(settings['corpus']).name}/manifest.txt`, `{Path(settings['corpus']).name}/inventory.csv`: 원문 목록과 원문 SHA-256
- 그래프: `{args.image.resolve()}`
"""
    (run / "report.md").write_text(report)
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib import font_manager
    from matplotlib.ticker import FixedLocator, FixedFormatter, NullLocator
    font = "/System/Library/Fonts/AppleSDGothicNeo.ttc"
    font_manager.fontManager.addfont(font)
    plt.rcParams.update({"font.family": font_manager.FontProperties(fname=font).get_name(),
                         "font.size": 12, "axes.unicode_minus": False})
    ink, muted, green = "#223039", "#68767F", "#16816E"
    fig, ax = plt.subplots(figsize=(13, 7.8), dpi=200)
    fig.subplots_adjust(left=.085, right=.965, bottom=.27, top=.77)
    fig.patch.set_facecolor("white")
    ax.set_xscale("log", base=2)
    ax.set_xlim(.78, 20.6)
    ax.set_ylim(0, max(times) / 60 * 1.24)
    ax.xaxis.set_major_locator(FixedLocator(workers))
    ax.xaxis.set_major_formatter(FixedFormatter([str(w) for w in workers]))
    ax.xaxis.set_minor_locator(NullLocator())
    ax.grid(axis="y", color="#E6EAED", linewidth=.8)
    ax.set_axisbelow(True)
    for side in ["top", "right"]:
        ax.spines[side].set_visible(False)
    for side in ["left", "bottom"]:
        ax.spines[side].set_color("#C9D0D5")
    ax.tick_params(axis="both", colors=muted, length=0, pad=10)
    ax.set_xlabel("적재 워커 스레드 수 (개, 2배 간격)", labelpad=15, color=ink)
    ax.set_ylabel("전체 적재 처리시간 (분)", labelpad=15, color=ink)
    ax.plot(workers, [t / 60 for t in times], color=green, linewidth=2.5,
            marker="o", markersize=8, markerfacecolor="white", markeredgewidth=2.3)
    ax.scatter([workers[best]], [times[best] / 60], s=110, facecolor=green,
               edgecolor="white", linewidth=1.8, zorder=4)
    for worker, seconds in zip(workers, times):
        ax.annotate(f"{seconds / 60:.2f}분\n({seconds:.1f}초)", (worker, seconds / 60),
                    xytext=(0, 13), textcoords="offset points", ha="center", color=ink, fontsize=12)
    fig.text(.085, .935, f"논문 {paper_count:,}편 · 스레드별 실제 적재 시간", fontsize=23, color=ink)
    fig.text(.085, .88, f"각 조건 1회 · 동일한 벡터 {expected:,}개 · 실제 본문 평균 {mean_tokens:,.0f}토큰", fontsize=13, color=muted)
    increase_note = " / " + " · ".join(f"{before}→{after}워커 +{percent:.1f}%" for before, after, percent in slower) if slower else ""
    fig.text(.085, .825, f"이번 실행 최단: {workers[best]}워커 · 1워커 대비 {reduction:.1f}% 단축" + increase_note, fontsize=13, color=green)
    fig.text(.085, .15, "API 접수 → 파싱·청킹 → 로컬 임베딩 → PostgreSQL HNSW 갱신 완료. 기동·예열 제외.", fontsize=11, color=muted)
    fig.text(.085, .11, "256토큰 · 오버랩 64 · MiniLM 384차원 · 배치 16 · DB 연결 풀 10개 · JVM 최대 힙 4GiB", fontsize=11, color=muted)
    fig.text(.085, .07, "각 점은 한 번의 실측값입니다. 반복 측정 전에는 최적 스레드 수와 작은 차이를 확정할 수 없습니다.", fontsize=11, color=muted)
    fig.text(.085, .03, "2026-12-02 · main d866a27 기반 실험 브랜치 · CPU 18코어 · 메모리 24GiB · 원본: measured/trials.csv", fontsize=10, color=muted)
    args.image.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(args.image, dpi=200, metadata={"Title": f"PaperShelf {paper_count}-paper worker scaling",
                "Description": "Source " + str(measured / "trials.csv") + "; one measured run per worker count"})
    plt.close(fig)
    print(json.dumps(validation, indent=2))
    print(run / "report.md")
    print(args.image.resolve())


if __name__ == "__main__":
    main()
