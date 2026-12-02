# 두 기법을 함께 적용한 Java HNSW 전체 삽입 시간

[반응형 그림으로 읽기와 갱신을 한 단계씩 따라가기](visual-guide.html)

8강의 락 구간 단축과 11강의 대상별 집계를 같은 인덱스에 적용했을 때, 새 벡터가 모두 그래프에 반영되기까지 걸리는 시간을 측정한다. 원본은 `com.github.jelmerk:hnswlib-core:1.2.1`이다. 실험 입력은 실제 논문에서 미리 계산한 MiniLM 384차원 벡터다. 함께 비교한 각 구현은 동일한 시작 그래프와 벡터 목록을 받는다.

| 구현 | 이웃 탐색 | 역방향 이웃 연결 |
| --- | --- | --- |
| 원본 | 이웃을 순회하고 거리를 계산하는 동안 노드 락을 보유 | 각 제안을 즉시 반영 |
| 8강만 적용 | 현재 계층의 이웃 ID를 락 안에서 복사한 뒤 거리 계산 | 각 제안을 즉시 반영 |
| 11강만 적용 | 원본과 동일 | 배치 안에서 같은 계층·같은 대상 노드의 제안을 모아 반영 |
| 두 기법 함께 적용 | 이웃 ID 복사 후 락 해제 | 같은 계층·대상 노드의 제안을 모아 반영 |

8강 변형이 바꾸는 탐색 함수는 `searchBaseLayer()`다. 11강 변형도 새 노드의 정방향 연결은 즉시 만들고, 배치의 삽입 워커들이 끝난 뒤 역방향 제안을 처리한다. 대상의 최대 이웃 수를 넘으면 원본의 거리·다양성 기반 이웃 선택 함수를 모인 후보에 적용한다.

원본과 두 기법을 함께 적용한 구현의 **전체 삽입 시간**을 직접 비교한다. 한 번의 삽입에는 탐색과 거리 계산, 새 노드 연결, 필요한 역방향 간선 반영이 들어간다. 묶음 방식은 배치를 구성하고 마지막 배치의 연결을 반영하는 시간까지 부담한다. JVM 기동, 기존 그래프 복원, 텍스트 임베딩, 사후 검증은 타이머 밖에서 수행한다. 배치 입력은 시작 시 이미 준비되어 있다.

묶음 크기는 최대 64개다. 새 노드의 역방향 연결이 배치 단위로 보이므로, 같은 입력에서도 즉시 연결할 때와 탐색 경로나 최종 이웃이 달라질 수 있다. 특히 중간에 이웃을 여러 번 솎는 것과 후보를 모아서 한 번 솎는 것은 HNSW의 이웃 선택 규칙에서 서로 다른 결과를 낼 수 있다. 그래서 시간 측정과 함께 새 벡터 검색, 그래프 구조, 정확 코사인 검색 대비 Recall@10을 확인한다. 서비스의 PostgreSQL/pgvector는 별도의 인덱스 구현을 사용한다.

## 2026-12-02 실측

앞서 단일 계층에서 **35~46% 단축**을 관측한 입력으로, 전체 HNSW 삽입에서는 두 기법을 함께 적용하자 **6.19ms(4.19%) 더 걸렸다**. 8번의 비교 중 6번에서 더 느렸다. 입력 순서와 규모를 바꾼 결과도 아래에 함께 기록했다.

| 기존 + 추가 벡터 | 추가 순서 | 전체 시간 변화 | 원본보다 빨랐던 비교 | 비교별 시간 감소율 범위 |
| --- | --- | ---: | ---: | ---: |
| 1,254 + 1,244 | 이전 이웃 갱신 실험과 동일한 논문별 연속 순서 | 6.19ms 증가 (4.19%) | 2/8 | −18.71%~+63.97% |
| 1,935 + 499 | 논문별 연속 | 0.86ms 감소 (1.36%) | 5/8 | −33.50%~+51.35% |
| 1,935 + 499 | 혼합 | 2.31ms 증가 (3.75%) | 3/8 | −12.34%~+54.68% |
| 10,470 + 100 | 혼합 | 8.41ms 증가 (44.68%) | 2/8 | −100.11%~+30.85% |

macOS arm64와 Temurin 21.0.6에서 비교했다. 블록마다 각 구현을 새 JVM에서 실행하고 같은 시작 그래프를 매번 복원했다. JVM별 예열 4회 후 측정 5회의 중앙값을 사용했다. 각 블록에서 원본 대비 차이(ms)와 변화율(%)을 각각 계산한 뒤 8개 값의 중앙값을 표에 적었다. 시간 감소율의 음수는 적용 후 더 오래 걸렸다는 뜻이다. 실행 순서를 교차했고 큰 편차를 보인 실행도 포함했다. 예를 들어 첫 행 7번째 비교에서 원본은 418.19ms, 두 기법을 적용한 구현은 150.69ms였다. 실시간 서비스에서 배치가 차기를 기다리는 시간은 추가로 측정해야 한다.

첫 행의 전체 노드 2,498개 중 진입점에서 도달 가능한 신규 노드는 매번 1,244개였다. 정확 코사인 검색 결과를 얼마나 되찾는지 나타내는 Recall@10의 중앙값은 원본 99.375%에서 두 기법 적용 후 98.906%로 내려갔다. 499개를 추가한 두 실험에서는 양쪽 모두 100%였고, 100개 추가에서는 양쪽 모두 중앙값 99.844%였다. 모든 조건에서 64개 신규 벡터의 자기 자신 또는 거리 동점 이웃 검색 검사도 통과했다.

[동일 입력 1,244개 비교](results/kernel-matched-paired.csv) · [동일 입력 검색 품질과 반복별 시간](results/kernel-matched-trials.csv) · [499개 논문별 순서](results/pilot-20-paper-paired.csv) · [499개 혼합](results/pilot-20-mixed-paired.csv) · [100개 혼합](results/pilot-100-mixed-paired.csv)

## 재현

[MiniLM 벡터 준비](../hnsw/README.md)를 마친 뒤 저장소 루트에서 Java 21과 Python 3으로 실행한다. 아래는 macOS의 JDK 21 선택 예시다. 측정 디렉터리는 새 경로를 사용한다.

```sh
export JAVA_HOME="$(/usr/libexec/java_home -v 21)"
export PATH="$JAVA_HOME/bin:$PATH"
python3 benchmarks/hnsw-combined/prepare.py runs/combined-build
python3 benchmarks/hnsw-combined/measure.py runs/pilot-20-minilm.tsv runs/combined-build runs/combined-paper --java-home "$JAVA_HOME" --updates 499 --order paper --cycles 2
python3 benchmarks/hnsw-combined/measure.py runs/pilot-20-minilm.tsv runs/combined-build runs/combined-mixed --java-home "$JAVA_HOME" --updates 499 --order shuffled --two-arms --base runs/combined-paper/base.index --cycles 2
python3 benchmarks/hnsw-combined/measure.py runs/pilot-100-minilm.tsv runs/combined-build runs/combined-100 --java-home "$JAVA_HOME" --updates 100 --order shuffled --cycles 2
```

`--base`에는 같은 벡터 분할로 생성한 신뢰할 수 있는 기준 그래프를 지정한다. 지정하지 않으면 실험용 기준 그래프를 새로 만든다. 데이터셋마다 미색인 벡터 64개를 질의로 남긴다. 논문별 순서 비교는 업데이트할 벡터만 논문 ID·문단·오프셋으로 정렬한다. `M=16`, `efConstruction=96`, `efSearch=64`, 워커 4개를 사용한다. `trials.csv`에 반복별 시간·검색·연결 검사를, `paired.csv`에 각 블록의 중앙값과 같은 블록의 원본 대비 차이를 기록한다. 변경한 라이브러리 소스에는 [Apache 2.0 라이선스](../hnsw-snapshot/LICENSE-Apache-2.0.txt)가 적용된다.

앞서 [단일 계층 이웃 갱신 실험](../graph/README.md)에서 35~46%를 측정한 입력과 정확히 맞추려면 아래와 같이 준비한다. 같은 20편에서 **동일한 1,254개 기존 벡터와 1,244개 신규 벡터를 기존 순서 그대로** 사용한다. 전체 HNSW의 추가 검증에 쓰는 질의 벡터 64개는 색인에 들어간 20편과 겹치지 않는 다른 논문에서 뽑는다. 기존 실험은 각 새 벡터의 후보 8개를 미리 고정했고, 전체 HNSW는 다층 그래프에서 후보를 직접 찾는다.

```sh
python3 benchmarks/graph/paper_orders.py runs/pilot-20-minilm.tsv runs/kernel-orders
python3 benchmarks/hnsw-combined/match_kernel.py runs/kernel-orders/paper.tsv runs/pilot-100-minilm.tsv runs/kernel-input.tsv
python3 benchmarks/hnsw-combined/measure.py runs/kernel-input.tsv runs/combined-build runs/combined-kernel --java-home "$JAVA_HOME" --updates 1244 --order presplit --two-arms --cycles 2
```
