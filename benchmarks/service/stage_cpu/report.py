"""Join validated completed trials, Instruments intervals and symbolized CPU samples."""
import csv
import hashlib
import json
from pathlib import Path
from statistics import median

from analyze import primary, spans
from evidence import locks, stacks
from figures import WORKERS, make
from prepare import BASE, ROOT, RUN

OUT = RUN / "report"


def read(file):
    return json.loads(file.read_text())

def trace_trial(workers):
    first=RUN/f"r1-w{workers}"
    if (first/"system/scheduler.json").exists():
        return first
    recovery=RUN/f"capture-w{workers}"
    return recovery if (recovery/"system/scheduler.json").exists() else first


def save_csv(path, rows):
    with path.open("w",newline="",encoding="utf-8-sig") as stream:
        writer=csv.DictWriter(stream,fieldnames=list(rows[0]))
        writer.writeheader();writer.writerows(rows)


def state_values(segments):
    total=sum(segments.values())
    ready=segments.get("Runnable",0)+segments.get("Preempted",0)
    running=segments.get("Running",0);blocked=segments.get("Blocked",0)
    return dict(thread_seconds=total,run_seconds=running,ready_seconds=ready,blocked_seconds=blocked,
                unobserved_seconds=segments.get("Unobserved",0),
                other_seconds=total-running-ready-blocked,run_pct=100*running/total,
                ready_pct=100*ready/total,rest_pct=100*(total-running-ready)/total)


def performance(path):
    m=primary(path);n=m["papers"];w=m["workers"];s=m["sums"];elapsed=m["elapsed"]
    db=sum(s[k] for k in ["prepare","insert","commit"])
    out=dict(trial=path.name,workers=w,papers=n,vectors=m["vectors"],elapsed=elapsed,throughput=m["throughput"])
    for k in ["window","model","input","onnx","output","prepare","insert","commit","metadata_commit"]:
        out[k]=s[k]/n
        out[k+"_ms"]=1000*s[k]/n
        out[k+"_caller_cpu_seconds_per_paper"]=s[k+"_cpu"]/n
    out.update(db_seconds_per_paper=db/n,embedding_rest=(s["window"]-s["onnx"])/n,
               slot_embed=s["window"]/w,slot_db=db/w,slot_rest=elapsed-(s["window"]+db)/w,
               slot_insert=s["insert"]/w,process_cores=m["processCpu"]/elapsed,
               helper_cores=m["helperCpu"]/elapsed,caller_cores=s["onnx_cpu"]/elapsed,
               helper_count=m["helperCount"],helper_count_measured=m["helperMeasured"],
               window_p95=m["p95"]["window"],onnx_p95=m["p95"]["onnx"],
               pool_pending_samples=m["poolWaitSamples"],pool_samples=m["poolSamples"],pool_peak=m["poolPeak"],
               vector_java_monitor_ms=s.get("vectors_monitor_ms",0),checksum=m["checksum"])
    events=[]
    for _,_,_,_,records in spans(path):
        for stage,a,b,_ in records:
            if stage=="onnx":events.extend(((a,1),(b,-1)))
    active=0;peak=0
    for _,change in sorted(events):
        active+=change;peak=max(peak,active)
    assert active==0 and 1<=peak<=w and out["slot_rest"]>0
    out["peak_onnx_calls"]=peak
    result=read(path/"result.json")
    assert not (set(m["javaWorkerTids"]) & set(result["sessionThreadIds"]))
    return out


def pair_changes(path4,path8):
    def get(p):
        with (p/"paper-seconds.csv").open() as stream:return {r["paper"]:r for r in csv.DictReader(stream)}
    a,b=get(path4),get(path8)
    assert a.keys()==b.keys() and len(a)==300
    rows=[]
    for paper in sorted(a):
        row={"paper":paper}
        for k in ["window","model","input","onnx","output","prepare","insert","commit"]:
            row[k+"_change_seconds"]=float(b[paper][k])-float(a[paper][k])
        rows.append(row)
    return rows


def fmt_change(x,unit="초"):
    return f"{x:+.2f}{unit}"


def generate():
    OUT.mkdir(parents=True,exist_ok=True)
    hashes=read(RUN/"corpus-sha256.json")
    assert len(hashes)==300 and all(hashlib.sha256((BASE/"corpus-300"/(key+".html")).read_bytes()).hexdigest()==v
                                    for key,v in hashes.items())
    paths=sorted(p.parent for p in RUN.glob("r*-w*/result.json"))
    trials=[performance(p) for p in paths]
    data={r["workers"]:dict(r) for r in trials if r["trial"].startswith("r1-")}
    assert set(data)==set(WORKERS)
    states={};state_csv=[];evidence={};proof_csv=[]
    for w in WORKERS:
        d=data[w];root=trace_trial(w);t=root/"system"
        ss=read(t/"scheduler.json")
        sp=read(t/"profile-summary.json") if (t/"profile-summary.json").exists() else stacks(root,t)
        lk=read(t/"locks-summary.json") if (t/"locks-summary.json").exists() else locks(root,t)
        states[w]={k:state_values(v) for k,v in ss["seconds"].items() if sum(v.values())>0}
        for k,v in states[w].items():state_csv.append(dict(workers=w,trial=root.name,stage=k,trace_window_seconds=ss["duration"],**v))
        evidence[w]=dict(duration=ss["duration"],spread=ss["anchorSpreadUs"],helper_identified=len(sp["helperOnnxStackTids"]),
                         java_locks=lk["events"].get("jdk.JavaMonitorEnter_embed",0),
                         java_parks=lk["events"].get("jdk.ThreadPark_embed",0),
                         all_ingest_monitors=lk["events"].get("jdk.JavaMonitorEnter",0))
        for group in ["caller","helper"]:
            c=sp["counts"][group];n=sum(c.values())
            d[group+"_matrix_pct"]=100*c.get("matrix",0)/n
            proof_csv.append(dict(workers=w,trial=root.name,group=group,samples=n,matrix=c.get("matrix",0),lock=c.get("lock",0),
                                  spin=c.get("spin",0),other=c.get("other",0),matrix_pct=d[group+"_matrix_pct"],
                                  java_monitors_in_embedding=evidence[w]["java_locks"],top_leaf=sp["topLeaves"][group][0][0]))
            evidence[w][group+"_n"]=n;evidence[w][group+"_lock"]=c.get("lock",0)
        assert len(sp["helperOnnxStackTids"])>0
    save_csv(OUT/"실행별-측정값.csv",trials)
    save_csv(OUT/"스레드-상태.csv",state_csv)
    save_csv(OUT/"CPU-함수표본.csv",proof_csv)
    pairs=pair_changes(RUN/"r1-w4",RUN/"r1-w8")
    save_csv(OUT/"동일논문-4대8.csv",pairs)
    make(OUT,data,states)
    write_report(data,states,evidence,trials,pairs)


def write_report(data,states,ev,trials,pairs):
    p,q=data[4],data[8]
    delta=lambda k:q[k]-p[k]
    fastest=min(data.values(),key=lambda r:r["elapsed"])
    old=read(BASE/"measured/r1-w4.json"),read(BASE/"measured/r1-w8.json")
    trace_span=[ev[w]["duration"] for w in WORKERS]
    table=[]
    def line(s=""):table.append(s)
    def image(name,alt):line();line(f"![{alt}]({name})");line()
    line("# 논문 300편에서 동시 적재 워커 수와 MiniLM 성능")
    line();line("[4워커 기준 절대시간과 증감량(ms) 그래프](4워커대비-ms.md)")
    line()
    line(f"4→8워커에서 논문당 임베딩은 **{p['window']:.2f}초 → {q['window']:.2f}초**였다. "
         f"이 중 ONNX 모델 계산의 경과시간이 **{p['onnx']:.2f}초 → {q['onnx']:.2f}초**로 변했다. "
         f"임베딩 증가분의 {100*delta('onnx')/delta('window'):.1f}%가 이 호출에 집중됐다. "
         f"같은 300편 중 {sum(r['onnx_change_seconds']>0 for r in pairs)}편에서 ONNX 호출이 더 오래 걸렸다.")
    line()
    line(f"8워커에서 ONNX 보조 스레드는 전체 적재 동안 평균 **{q['helper_cores']:.2f}코어 상당**을 사용했다. "
         f"동시에 Java 워커가 ONNX 호출 안에서 쓴 CPU는 평균 **{q['caller_cores']:.2f}코어 상당**이었다. "
         f"ONNX 보조 스레드의 CPU 표본 {ev[8]['helper_n']:,}개 중 **{q['helper_matrix_pct']:.1f}%**에 행렬곱 함수가 잡혔다. "
         f"Java 워커가 ONNX 호출 중 CPU 차례를 기다린 비율은 **{states[4]['onnx']['ready_pct']:.1f}% → {states[8]['onnx']['ready_pct']:.1f}%**였다. "
         "모델 계산이 CPU를 많이 사용했고 동시 호출이 늘자 스케줄링 대기가 커졌다는 해석을 지지한다. "
         "표본에서 식별한 락 경합은 아래에 별도로 수치화했다.")
    line();line("## 전체 처리 시간과 처리량");line()
    line("첫 실행은 모든 조건에 같은 방식의 짧은 운영체제 추적과 JFR를 적용했다. 아래 수치와 그래프는 첫 실행끼리 비교한 값이다.")
    line();line("| 워커 | 스케줄러 풀 크기 | 완료 시간(초) | 벡터/초 | 동시 ONNX 호출 최대 | DB 연결 대기 관측/표본 |")
    line("|---:|---:|---:|---:|---:|---:|")
    for w,r in sorted(data.items()):line(f"| {w} | {w+1} | {r['elapsed']:.2f} | {r['throughput']:.2f} | {r['peak_onnx_calls']} | {r['pool_pending_samples']}/{r['pool_samples']} |")
    line();line(f"이 다섯 번 중 가장 짧은 실행은 **{fastest['workers']}워커 {fastest['elapsed']:.2f}초**였다. "
                "동시 ONNX 호출 최대치는 시작·종료가 겹친 실제 호출 수다. Hikari 연결 풀은 최대 10개이며 연결 대기 표본은 측정 순간에 대기 요청이 하나 이상이었던 횟수다.")
    hi=data[16]
    line();line(f"**16워커를 설정했을 때 동시에 겹친 모델 추론은 최대 {hi['peak_onnx_calls']}개**였다. "
                f"DB 연결을 기다리는 요청이 {hi['pool_samples']}개 표본 중 {hi['pool_pending_samples']}개에서 잡혔다. "
                "현재 코드는 벡터 인덱싱 트랜잭션에서 먼저 DB를 조회한 뒤 같은 트랜잭션 안에서 임베딩을 실행한다. "
                "따라서 16워커에서는 DB 연결 확보도 모델에 동시에 진입할 수 있는 작업 수에 영향을 준다.")
    image("01-throughput.png","워커별 전체 소요 시간과 초당 적재량")
    line("## 임베딩과 DB 저장");line()
    line("같은 논문의 모든 배치 호출을 더하고 300편 평균을 냈다. P95는 300편을 소요시간 순으로 놓았을 때 285번째 논문의 값이다. 임베딩 전체, 모델 호출, ONNX는 서로 포함되는 구간이다.")
    line();line("| 워커 | 임베딩 전체(초/편) | model.embed(초/편) | 입력 준비 | ONNX | 결과 정리 | 임베딩 P95 |")
    line("|---:|---:|---:|---:|---:|---:|---:|")
    for w,r in sorted(data.items()):line(f"| {w} | {r['window']:.4f} | {r['model']:.4f} | {r['input']:.3f} | {r['onnx']:.3f} | {r['output']:.3f} | {r['window_p95']:.2f} |")
    image("02-embedding.png","임베딩 전체와 단계별 논문당 시간")
    line("모델 입력에는 토큰화와 ONNX 텐서 준비, 결과 정리에는 출력 복사·평균 풀링·배열 변환이 들어간다. 모델 내부 구간 합계와 model.embed() 사이에는 Spring 호출 준비·반환 비용도 있다.")
    line();line("| 워커 | 벡터 행 준비(ms/편) | JDBC INSERT(ms/편) | 벡터 커밋(ms/편) | 메타데이터 커밋(ms/편) |")
    line("|---:|---:|---:|---:|---:|")
    for w,r in sorted(data.items()):line(f"| {w} | {r['prepare_ms']:.2f} | {r['insert_ms']:.2f} | {r['commit_ms']:.2f} | {r['metadata_commit_ms']:.2f} |")
    image("03-db.png","DB 준비, 배치 쓰기, 실제 커밋 시간")
    line("벡터 DB 저장은 JDBC 행 준비·배치 INSERT·벡터 트랜잭션 커밋을 합산했다. 논문·문단 메타데이터는 별도 트랜잭션이므로 커밋을 별도 표시했다. INSERT는 앱에서 본 응답시간이며 pgvector 인덱스 유지, DB 처리, 통신·스케줄링이 함께 들어간다. PostgreSQL 내부 CPU나 HNSW 거리 계산 시간만을 뜻하지 않는다.")
    line();line("## 워커 한 자리당 시간");line()
    line("| 워커 | 임베딩(초) | 벡터 DB 저장(초) | 나머지 작업·빈 시간(초) | 전체(초) |")
    line("|---:|---:|---:|---:|---:|")
    for w,r in sorted(data.items()):line(f"| {w} | {r['slot_embed']:.2f} | {r['slot_db']:.2f} | {r['slot_rest']:.2f} | {r['elapsed']:.2f} |")
    line();line(f"4→8워커 변화는 임베딩 **{fmt_change(delta('slot_embed'))}**, 벡터 DB 저장 **{fmt_change(delta('slot_db'))}**, "
                f"다른 작업과 빈 시간 **{fmt_change(delta('slot_rest'))}**로, 합계는 실제 전체 시간 변화 **{fmt_change(delta('elapsed'))}**다. "
                "워커 한 자리당 환산값은 병렬 작업의 부담을 비교하는 지표다. 특정 단계를 없앴을 때 단축될 시간은 별도 대조 실험이 필요하다.")
    image("04-worker-time.png","워커 한 자리당 각 단계 시간")
    line("## CPU를 쓰던 시간과 기다리던 시간");line()
    line("측정은 macOS System Trace에서 300편 중 120편 완료를 기준으로 요청했다. 기록 요청 길이는 12초이며 실제 기록에서 Java와 Instruments가 공통으로 남긴 첫·마지막 시간표식 사이만 사용했다. 스레드 상태를 실제 호출의 시작·종료 시각과 교차시켰다. 실행 준비 후 배정 대기와 선점 후 재배정 대기는 각각 Runnable, Preempted이며 둘을 더해 CPU 차례 대기로 표시했다.")
    for w in WORKERS:
        if trace_trial(w).name!=f"r1-w{w}":
            line();line(f"{w}워커의 첫 System Trace는 저장되지 않아 같은 300편을 다시 실행했다. OS 상태·호출 스택·JFR에는 재실행 `{trace_trial(w).name}`의 호출 로그와 추적을 함께 사용했다. 첫 실행의 경과시간은 그대로 표시했다.")
    line();line("| 워커 | 유효 표본(초) | Java 워커 실행 / CPU 대기(스레드·초) | ONNX 보조 실행 / CPU 대기(스레드·초) | Java CPU 대기율 | 보조 CPU 대기율 |")
    line("|---:|---:|---:|---:|---:|---:|")
    for w in WORKERS:
        j=states[w]["onnx"];h=states[w]["helper_onnx"]
        line(f"| {w} | {ev[w]['duration']:.2f} | {j['run_seconds']:.2f} / {j['ready_seconds']:.2f} | {h['run_seconds']:.2f} / {h['ready_seconds']:.2f} | {j['ready_pct']:.1f}% | {h['ready_pct']:.1f}% |")
    line();line(f"위 수치는 각 실행의 **{min(trace_span):.2f}~{max(trace_span):.2f}초 표본**에서 여러 스레드의 시간을 합산한 값이다. "
                "보조 스레드는 하나 이상의 ONNX 호출이 실행 중인 구간의 합집합에서 집계했다. 여러 논문이 세션을 공유하기 때문에 이 시간을 특정 논문에 나누거나 300편 전체 대기시간으로 환산하지 않았다. "
                "스케줄러 추적에 드러나지 않은 짧은 구간은 기타에 포함하고 CSV의 unobserved_seconds에 따로 표시했다.")
    line();line(f"300편 전 구간에서 Java 호출 스레드가 ONNX 안에서 직접 쓴 CPU는 4워커에서 논문당 **{p['onnx_caller_cpu_seconds_per_paper']:.2f} CPU초**, "
                f"8워커에서 **{q['onnx_caller_cpu_seconds_per_paper']:.2f} CPU초**였다. 같은 호출의 경과시간은 각각 {p['onnx']:.2f}초, {q['onnx']:.2f}초다. "
                "두 값의 차이에는 보조 작업의 결과 대기 등도 들어간다. CPU 차례 대기만 분리한 값은 위 추적 표에 표시했다.")
    image("05-cpu-wait.png","ONNX 계산 중 Java와 모델 보조 스레드의 CPU 실행·차례 대기")
    image("07-stage-waits.png","4·8워커 단계별 Java 스레드 상태")
    line("## 행렬곱과 락 경합의 증거");line()
    line("| 워커 | JVM 전체 평균 코어 | ONNX 호출 / 보조 평균 코어 | 행렬곱 CPU 표본 비율(호출 / 보조) | 락 함수 CPU 표본(호출 / 보조) | 임베딩 Java 모니터 진입 대기 ≥1ms |")
    line("|---:|---:|---:|---:|---:|---:|")
    for w,r in sorted(data.items()):
        e=ev[w];line(f"| {w} | {r['process_cores']:.2f} | {r['caller_cores']:.2f} / {r['helper_cores']:.2f} | {r['caller_matrix_pct']:.1f}% / {r['helper_matrix_pct']:.1f}% | {e['caller_lock']}/{e['caller_n']:,} · {e['helper_lock']}/{e['helper_n']:,} | {e['java_locks']}회 |")
    line();line("전체 CPU는 누적 CPU초를 실제 완료시간으로 나눴다. 보조 스레드는 ONNX 세션 생성 전후에 생긴 OS 스레드 ID로 식별하고, CPU 스택의 libonnxruntime.dylib으로 확인했다. 호출 스레드는 ONNX 구간에서 직접 쓴 CPU를 집계했다. PostgreSQL은 별도 프로세스다.")
    line();line(f"4·8워커의 22초 JFR에서 임베딩 호출 스택에 잡힌 1ms 이상 Java 모니터 진입 대기는 각각 {ev[4]['java_locks']}회와 {ev[8]['java_locks']}회였다. "
                f"8워커에서 Java 워커가 ONNX 호출 중 블록된 시간은 표본 합계 {states[8]['onnx']['blocked_seconds']:.3f}스레드·초였다. "
                "실행 중 호출 스택에는 MLAS 행렬곱 커널이 빈번하게 나타났다. 이 자료에서는 Java 객체 락에서 잠들어 있는 현상보다 행렬 연산과 CPU 재배정 대기가 크게 관측된다. "
                "1ms 미만 Java 락, 표본 사이의 네이티브 락·스핀이나 메모리 대역폭 영향의 전체 크기는 분리하지 못했다.")
    image("06-cpu-work.png","JVM과 모델 스레드 CPU 사용량 및 행렬곱 표본 비율")
    line("## 반복 측정과 적용 범위");line()
    line("| 회차 | 중간 System Trace/JFR | 4워커 전체(초) | 8워커 전체(초) | 전체 변화(초) | 임베딩 변화(초/편) |")
    line("|---:|:---|---:|---:|---:|---:|")
    repeats=[]
    for i in (1,2,3):
        by={r["workers"]:r for r in trials if r["trial"].startswith(f"r{i}-")}
        if 4 in by and 8 in by:
            change=by[8]["elapsed"]-by[4]["elapsed"];repeats.append(change)
            line(f"| {i} | {'기록' if i==1 else '미기록'} | {by[4]['elapsed']:.2f} | {by[8]['elapsed']:.2f} | {change:+.2f} | {by[8]['window']-by[4]['window']:+.2f} |")
    line();line(f"기존 공유 모델 실험에서 4→8워커는 {old[0]['elapsedSeconds']:.2f}초 → {old[1]['elapsedSeconds']:.2f}초였다. "
                f"이번 완료된 {len(repeats)}쌍의 전체 시간 변화 범위는 {min(repeats):+.2f}~{max(repeats):+.2f}초다. "
                "첫 회에는 추적·프로파일링 비용이 들어가며 그 크기는 분리 측정하지 않았다. 1·2·16워커는 각 1회로 작은 차이를 최적값으로 일반화하기 어렵다.")
    tokens=read(BASE/"validation.json")["actualMeanBodyTokens"]
    line();line(f"매번 같은 HTML 300개를 10편씩 30개 작업으로 나눴다. 논문당 본문은 실측 평균 {tokens:,.2f}토큰이었다. 각 실행 전에 빈 테이블과 HNSW의 유효 상태를 확인했고, 모든 본 실험에서 최종 벡터 체크섬이 일치했다. JVM 하나가 MiniLM 모델 객체 하나와 ONNX 세션 하나를 공유한다. ONNX 내부 연산 스레드는 기본 설정을 사용했고 CPU 상한은 설정하지 않았다. 스케줄러 풀 크기는 설정 워커 수 + 1이다. 청크 256토큰, 중첩 64, 384차원 임베딩, 임베딩 배치 최대 16, 윈도당 최대 4배치, Hikari 풀 최대 10을 고정했다.")
    line();line("### 원자료");line()
    line("- [실행별 300편 결과 CSV](./실행별-측정값.csv)")
    line("- [같은 논문의 4→8워커 시간 차이 CSV](./동일논문-4대8.csv)")
    line("- [단계별 스레드 상태 CSV](./스레드-상태.csv)")
    line("- [CPU 호출 스택 표본 CSV](./CPU-함수표본.csv)")
    line("- [실행 로그·System Trace·JFR 원본](../../../RAG_performance/runs/stage-cpu-300-20261203/)")
    (OUT/"결과.md").write_text("\n".join(table)+"\n")


if __name__=="__main__":
    generate()
