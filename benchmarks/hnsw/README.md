# JVM HNSW 증분 삽입 실험

실제 논문 청크의 MiniLM 벡터를 Java HNSW 구현에 삽입하고, 삽입이 끝난 그래프의 검색 정확도를 측정한다. Java 라이브러리는 `com.github.jelmerk:hnswlib-core:1.2.1`이며 벤치마크 전용 Gradle 소스 세트에서 사용한다. 서비스 검색은 PostgreSQL의 pgvector에서 실행한다. [HNSW 구현](https://github.com/jelmerk/hnswlib)

## 재현

프로젝트 루트에서 Java 21 및 모델을 준비한 후 실행한다. 결과를 보존하기 위해 임베딩 출력은 새 경로를 지정한다. 최초 실행에는 모델과 DJL의 네이티브 라이브러리 다운로드가 필요하다.

```sh
python3 scripts/fetch_corpus.py corpus/pilot-20
./scripts/setup-model.sh
./gradlew exportVectors --args='corpus/pilot-20 runs/pilot-20-minilm.tsv'
./gradlew -q benchmarkHnsw --args='runs/pilot-20-minilm.tsv 3 1,2,4'
# 같은 수의 업데이트를 서로 다른 크기의 코퍼스에서 비교할 때
./gradlew -q benchmarkHnsw --args='runs/pilot-20-minilm.tsv 3 1,2,4 100'
./gradlew -q benchmarkHnsw -PhnswJfr=runs/hnsw-w4.jfr --args='runs/pilot-20-minilm.tsv 1 4'
```

예제 코퍼스 HTML은 [코퍼스 사용법](../../corpus/README.md)에 따라 내려받는다. Export는 서비스의 HTML 파서, 기본 청커(최대 256토큰, overlap 0), 384차원 MiniLM과 16개 단위 임베딩을 사용한다. TSV 각 행에는 청크 식별자와 공백 구분 벡터가 탭으로 분리되어 있다.

## 실험 설계

- 행을 고정 시드 8401로 섞고 약 20%(또는 인자로 지정한 개수)를 신규 삽입 대상으로, 최대 64개를 미색인 질의로 떼어 둔다. 나머지를 순차 삽입해 기준 HNSW 스냅샷을 한 번 생성한다. 각 반복 시 같은 스냅샷을 복원한다. 라이브러리는 노드의 레벨을 무작위로 정하므로 JVM을 다시 실행하면 그래프 모양은 달라질 수 있다.
- 거리 함수는 cosine, M은 16, efConstruction은 96, efSearch는 64다. 워커 수별 한 번씩 예열한 뒤 측정 라운드마다 실행 순서를 회전한다. 삽입 시간에는 라이브러리의 작업 큐와 스레드 풀 생성, 후보 탐색, 간선 연결이 들어간다. 스냅샷 복원과 정확도 계산은 측정 구간 밖에서 수행한다.
- 검색에 쓰는 질의는 따로 남긴 논문 청크 임베딩이다. 질의당 정확한 코사인 거리 기준 상위 10개의 경계값을 전수 계산하고 HNSW 결과가 돌려준 고유 청크 10개 중 이 경계에 든 비율을 센다. 동점 청크는 동일하게 인정한다. query_p95_us는 삽입이 끝난 뒤 질의를 한 스레드에서 순차 실행한 지연시간이다. 실제 사람이 한 질문에 대한 RAG 답변 품질은 별도 평가가 필요하다.
- JFR은 삽입 구간에서만 `jdk.JavaMonitorEnter` 임계값을 0으로 설정한다. `indexer-*` 스레드가 `HnswIndex$Node` 모니터에 진입할 때 기록된 경합의 횟수와 누적 시간을 센다. JFR 실행은 독립된 진단 실험이며 스레드별 대기시간은 서로 겹칠 수 있다. 전역 ReentrantLock의 대기는 이 집계의 범위를 벗어난다.

## pilot-20 실측

Eclipse Temurin OpenJDK 21.0.6, macOS arm64에서 arXiv 논문 20편의 384차원 벡터 2,498개를 사용했다. TSV SHA-256은 `11228a7d4d358f6891154880120f7858cfc7bda77f1ffde225bdd643199e9859`다. 기준 그래프 1,935개에 499개를 삽입하고 64개 질의로 측정했다. 동일한 원문을 Spring 서비스 워커 1개로 PostgreSQL에 적재한 후 내보낸 2,498개 청크의 식별자와 959,232개 float32 좌표가 이 입력과 모두 일치했다.

| 삽입 워커 | 삽입 시간 중앙값 | 초당 삽입 중앙값 | 3회 Recall@10 | 별도 JFR의 노드 모니터 경합 횟수 |
| ---: | ---: | ---: | ---: | ---: |
| 1 | 372.763 ms | 1,338.65 | 1.000 | 0 |
| 2 | 223.503 ms | 2,232.63 | 1.000 | 37 |
| 4 | 125.021 ms | 3,991.32 | 1.000 | 73 |

4워커에서 세 번의 삽입 시간은 121.5~228.6 ms였다. 이 표는 수천 벡터 규모에서 노드 모니터 경합을 직접 관측한 결과다. 더 큰 그래프의 처리량과 서비스 전체의 주된 병목을 판단하려면 그 규모에서 각각 측정해야 한다.

4워커에서 관측한 73건 중 59건은 하위 계층에서 후보를 탐색하는 `searchBaseLayer`, 8건은 `add` 안에서 상위 계층의 이웃을 읽는 위치, 6건은 역방향 간선을 연결하는 `mutuallyConnectNewElement`에서 발생했다. 즉 이 삽입 작업에서는 이웃을 탐색하기 위해 노드 락을 얻는 지점에서 대기 사건이 가장 많았다. 기록된 스택은 대기하는 스레드의 위치를 보여주며, 락을 보유한 스레드의 작업은 이 집계에서 알 수 없다. [소스 행별 JFR 집계](results/pilot-20-jfr-sites.csv)

[반복별 처리량·검색 결과](results/pilot-20-trials.csv) · [독립 JFR 실행의 노드 경합 집계](results/pilot-20-jfr.csv)

## pilot-100 실측과 고정 크기 증분 삽입

논문 100편에서 실제 MiniLM 벡터 10,634개를 얻었다. 첫 20편의 원문 SHA-256, 모델과 토크나이저 해시, 앞서 생성한 2,498개 벡터 TSV의 해시를 확인한 뒤 그 행들을 재사용하고 새 논문 80편에서 8,136개를 더 계산했다. 합친 TSV에서 차원, 유한값, 청크 ID 유일성과 논문 순서까지 검증했다. 전체 TSV SHA-256은 `1a5b3c0942f88be479c7e475e30dedd354221dd6500985f7f2715e2a61aedd7e`이다.

| 측정 대상 | 기존 벡터 | 새 벡터 | 1워커 삽입 | 2워커 삽입 | 4워커 삽입 | Recall@10 범위 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 20편, 고정 100개 | 2,334 | 100 | 40.151 ms | 20.718 ms | 11.868 ms | 1.0000 |
| 100편, 고정 100개 | 10,470 | 100 | 62.042 ms | 32.208 ms | 17.538 ms | 0.9969 |
| 100편, 전체 벡터의 20% | 8,444 | 2,126 | 1,855.625 ms | 680.811 ms | 395.439 ms | 0.9969~0.9984 |

표의 각 시간은 3회 중앙값이다. 100편에서 2,126개를 추가했을 때 1·2·4워커의 초당 처리량 중앙값은 각각 1,146개, 3,123개, 5,376개였다. 고정 100개 삽입에서 기준 그래프 크기를 2,334개에서 10,470개로 키웠을 때 4워커 삽입 시간은 11.868 ms에서 17.538 ms가 됐다. 두 코퍼스는 벡터의 분포도 다르며 이 결과로 100만 개 그래프의 삽입 시간을 추정할 수 없다.

100편에서 기준 그래프 8,444개를 한 번 저장하고, 이 동일한 스냅샷으로 워커 수별 JFR 진단을 따로 실행했다. 2,126개를 삽입하며 관측한 노드 모니터 경합은 1·2·4워커에서 각각 0건, 22건, 95건이었다. 4워커의 95건 중 71건은 하위 계층 후보 탐색, 20건은 상위 계층 이웃 탐색, 4건은 역방향 간선 갱신 위치에서 발생했다. 이 노드 모니터들에 대한 합산 대기시간은 12.846 ms였다.

```sh
python3 scripts/fetch_corpus.py corpus/pilot-100 --reuse-shard corpus/pilot-20
./gradlew -q exportVectors --args='corpus/pilot-100 runs/pilot-100-minilm.tsv'
./gradlew -q benchmarkHnsw -PhnswSaveBase=runs/pilot-100-hnsw-base.ser --args='runs/pilot-100-minilm.tsv 3 1,2,4'
./gradlew -q benchmarkHnsw --args='runs/pilot-100-minilm.tsv 3 1,2,4 100'
for workers in 1 2 4; do
  ./gradlew -q benchmarkHnsw -PhnswLoadBase=runs/pilot-100-hnsw-base.ser \
    -PhnswJfr="runs/pilot-100-hnsw-w${workers}.jfr" --args="runs/pilot-100-minilm.tsv 1 ${workers}"
done
```

[20편·100개 삽입](results/pilot-20-fixed100.csv) · [100편·100개 삽입](results/pilot-100-fixed100.csv) · [100편·2,126개 삽입](results/pilot-100-trials.csv) · [100편 JFR 집계](results/pilot-100-jfr.csv) · [100편 소스 행별 집계](results/pilot-100-jfr-sites.csv)
