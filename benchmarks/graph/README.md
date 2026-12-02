# 그래프 이웃 목록 갱신 실험

신규 벡터가 기존 노드에 제안한 역방향 연결을 반영할 때, 노드 락의 범위와 노드별 묶음 처리가 미치는 영향을 비교한다. 입력은 실제 임베딩을 재생할 수 있는 UTF-8 TSV다. 각 행에 고유 ID, 탭, 공백으로 구분한 벡터 좌표를 쓴다. 빈 줄과 `#` 주석은 건너뛴다. 좌표는 행마다 같은 차원이어야 하고 코사인 거리를 계산할 수 있어야 한다.

Java 21 이상에서 프로젝트 루트에서 실행한다. 인자는 순서대로 이웃 수, 기존 노드 수, 반복 횟수, 배치 크기다. `auto`는 입력의 앞 절반을 기존 노드로 사용한다.

```sh
java benchmarks/graph/GraphUpdateBench.java runs/vectors.tsv 8 auto 5 64 > runs/graph.csv
```

- **LOCKED**는 기존 노드의 모니터를 잡은 채 후보들의 코사인 거리를 계산하고 이웃 목록을 갱신한다.
- **OPTIMISTIC**은 불변 이웃 배열을 읽고 모니터 밖에서 거리 순위를 계산한다. 모니터 획득 후 배열이 바뀌었으면 최신 목록으로 재시도한다.
- **GROUPED**는 같은 배치에서 같은 기존 노드로 향하는 연결을 모은 뒤 OPTIMISTIC과 동일한 갱신 코드를 실행한다. 그룹을 만드는 시간도 측정에 포함한다.

각 정책은 동일한 배치 시작 시점의 기존 벡터만 대상으로 한다. 입력 순서를 고정하고 새 벡터마다 기존 벡터 중 가까운 K개를 미리 계산한다. 기존 노드에 대한 역방향 제안은 제안별로 현재 이웃과 합쳐 코사인 거리 순으로 K개를 유지한다. 거리 값이 같으면 입력 행 순서로 결정한다. 각 실행이 끝나면 모든 노드의 최종 이웃 목록을 해당 노드의 전체 후보를 한꺼번에 순위화한 결과와 대조한다.

`kernel_ms`는 고정 스레드 풀에서 배치 발송, 그룹화, 갱신, 배치 완료 대기를 합한 경과시간이다. 기존 그래프와 이웃 후보를 미리 생성하는 시간 및 정답 검사 시간은 따로 둔다. 단일 계층의 이웃 갱신만 측정하므로 실제 HNSW 탐색·다층 구축·서비스 응답시간과 Recall은 별도 지표다. 후보 준비에는 벡터 수의 제곱에 비례하는 거리 계산이 필요하므로 고정된 소규모 표본에서 사용한다.

`edge_proposals`는 역방향 제안 수다. `distinct_targets_by_batch`는 각 배치의 고유 대상 수를 합산한 값이다. 둘의 차이로 같은 노드를 묶을 기회를 확인할 수 있다. `monitor_entries`는 모니터 획득 횟수다. `monitor_enter_ns_sum`은 획득 직전부터 획득 직후까지 센 모든 스레드의 누적 시간으로, 대기 없는 진입과 타이머 비용도 포함한다. `monitor_hold_ns_sum`은 모니터 안에 진입한 직후부터 해제 직전까지의 구간을 모든 스레드에 걸쳐 합산한 값이다. `retries`는 낙관적 갱신 실패 후 재계산한 횟수, `published_lists`는 실제 이웃 배열 교체 수, `cosine_scores`는 갱신 구간 거리 평가 수다. 여러 스레드의 진입시간 합계를 전체 경과시간의 비율로 해석할 수 없다.

설정별 워밍업 1회 이후 워커 1·2·4개와 세 정책을 고정 시드로 순서를 섞어 비교한다. 동일 입력 파일과 배치 순서, JVM, 워커 수에서 정책별 반복 실행 중앙값을 비교한다. 관심 있는 주제별·혼합 순서를 비교하려면 TSV의 벡터는 그대로 두고 행의 순서를 바꿔 별도 실행한다. 입력 규모가 작으면 스레드 준비·스케줄링·JIT 효과가 결과를 크게 바꿀 수 있다.

실제 경합으로 기록된 진입은 JFR로 별도 확인할 수 있다. 시간을 비교한 실행과 별개의 진단 실행을 사용한다. 아래 설정은 짧은 이벤트를 포함하므로 측정 오버헤드가 있다. 출력 이벤트 중 `monitorClass`가 `GraphUpdateBench$Node`인 항목을 본다.

```sh
mkdir -p runs/graph-jfr/classes
javac -d runs/graph-jfr/classes benchmarks/graph/GraphUpdateBench.java
jfr configure --input none '+jdk.JavaMonitorEnter#enabled=true' '+jdk.JavaMonitorEnter#threshold=0ms' '+jdk.JavaMonitorEnter#stackTrace=true' --output runs/graph-jfr/monitor.jfc
java -XX:StartFlightRecording=settings=runs/graph-jfr/monitor.jfc,filename=runs/graph-jfr/graph.jfr -cp runs/graph-jfr/classes GraphUpdateBench runs/vectors.tsv 8 auto 5 64
jfr print --events jdk.JavaMonitorEnter runs/graph-jfr/graph.jfr
```

논문별 갱신이 몰릴 때와 여러 논문이 섞일 때를 비교하려면 PaperShelf가 내보낸 `논문:문단:오프셋` ID를 사용한다. 아래 스크립트는 각 논문에서 홀수 번째 청크를 공통 기반으로 고정하고 나머지 청크를 논문별 순서와 논문 간 순환 순서로 배열한다. 새로 생성할 출력 폴더를 지정한다. 두 순서 각각에서 정책별 결과를 비교하고 중복 대상의 변화는 실측값으로 해석한다.

```sh
base_nodes=$(python3 benchmarks/graph/paper_orders.py runs/vectors.tsv runs/orders)
for order in paper interleaved; do
    java benchmarks/graph/GraphUpdateBench.java "runs/orders/$order.tsv" 8 "$base_nodes" 5 64 > "runs/orders/$order.csv"
done
```

## 논문 20편 측정 결과

실제 arXiv HTML 20편에서 생성한 MiniLM 384차원 벡터 2,498개를 사용했다. 기반 노드는 1,254개, 추가 노드는 1,244개, 이웃 수는 8개, 배치는 64개다. 원본 임베딩 TSV의 SHA-256은 `11228a7d4d358f6891154880120f7858cfc7bda77f1ffde225bdd643199e9859`다. macOS arm64에서 Temurin 21.0.6을 사용했다. 두 입력 순서에서 각각 새 JVM을 두 번 시작하고 각 JVM에서 세 정책을 워커 1·2·4개로 다섯 번씩 실행했다. 측정한 그래프 180개 모두 기준 이웃 목록과 일치했다.

다음 값은 워커가 4개일 때 JVM별 갱신 구간 5회 중앙값이다. 감소율은 같은 JVM에서 LOCKED와 GROUPED의 경과시간을 비교한 값이다.

| 추가 청크 입력 순서 | JVM | LOCKED | OPTIMISTIC | GROUPED | 시간 감소율 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 논문별 연속 | 1 | 10.363 ms | 9.330 ms | 5.564 ms | 46.3% |
| 논문별 연속 | 2 | 11.321 ms | 11.411 ms | 7.393 ms | 34.7% |
| 논문 간 순환 | 1 | 17.294 ms | 19.323 ms | 14.539 ms | 15.9% |
| 논문 간 순환 | 2 | 9.703 ms | 11.510 ms | 8.137 ms | 16.1% |

두 순서 모두 역방향 제안은 9,952건이었다. 논문별 연속 입력에서 GROUPED는 모니터 진입을 9,952회에서 3,615회로, 거리 평가를 89,568회에서 38,872회로 줄였다. 순환 입력에서는 각각 6,299회와 60,344회까지 줄었다. 같은 노드로 향한 제안을 모으면 락 획득과 기존 이웃 점수 재계산을 함께 절약한다. 따라서 전체 시간 감소분에서 락이 단독으로 기여한 비율은 이 측정만으로 분리할 수 없다.

논문별 연속 입력으로 따로 실행한 JFR에서 워커 4개의 측정 5회를 합산하면 기존 노드의 모니터 경합 이벤트는 LOCKED 483회(누적 8.818 ms), OPTIMISTIC 1회(누적 0.018 ms), GROUPED 0회였다. OPTIMISTIC은 이 진단에서 경합 이벤트를 줄였지만, 위 네 조건에서 일관된 시간 단축을 보이지 않았다. 실제 서비스의 병목 여부는 검색·삽입을 포함한 인덱스에서도 측정해야 한다.

[반복별 전체 시간과 계수](results/pilot-20-trials.csv) · [JFR 경합 집계](results/pilot-20-jfr.csv)
