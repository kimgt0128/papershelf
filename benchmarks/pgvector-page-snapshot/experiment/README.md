# 논문 100편으로 PostgreSQL HNSW 적재 비교

Spring 서비스가 같은 원문을 읽고 CPU에서 MiniLM 벡터를 새로 만들어 PostgreSQL에 저장한다. PostgreSQL의 pgvector가 `INSERT` 안에서 실제 HNSW 그래프를 갱신한다. 같은 서비스 JAR을 사용하고 PostgreSQL 이미지의 `vector.so`만 원본과 패치로 바꾼다.

## 결과

Apple M5 Pro에서 후보 하나를 읽을 때 페이지 락을 잡아 둔 시간은 **376.76ns에서 345.37ns로 8.33% 줄었다**. 100편 전체 적재 시간은 조건별 6회 평균 **28,199ms에서 28,607ms로 408ms 늘었다(+1.45%)**. 6쌍 중 패치가 빨랐던 경우는 2쌍이었다.

| 100편 적재 지표 | 원본 | 패치 | 기존 대비 |
|---|---:|---:|---:|
| 실제 경과시간 | 28,199ms | 28,607ms | +1.45% |
| 처리량 | 399.45벡터/초 | 393.75벡터/초 | −1.43% |
| JDBC 배치 쓰기 | 169.22ms/편 | 174.73ms/편 | +3.26% |
| 임베딩 | 1,854.41ms/편 | 1,875.57ms/편 | +1.14% |
| PostgreSQL 컨테이너 CPU 사용 | 1.467 CPU-ms/벡터 | 1.516 CPU-ms/벡터 | +3.39% |
| 서비스 JVM CPU 사용 | 36.658 CPU-ms/벡터 | 37.101 CPU-ms/벡터 | +1.21% |
| 후보당 페이지 락 획득 함수 시간 · 별도 진단 | 20.01ns | 20.19ns | +0.86% |
| 후보당 페이지 락 보유시간 · 별도 진단 | 376.76ns | 345.37ns | −8.33% |

패치에서 100편당 평균 8,291,181회의 후보 거리 계산을 기록했다. 이때마다 384차원 좌표를 한 번씩 복사하므로 좌표 데이터만 계산하면 약 12.74GB다. 복사로 소비한 CPU 시간과 실제 메모리 대역폭은 별도로 측정하지 않았다. 임베딩과 SQL 쓰기는 여러 워커에서 동시에 진행된다. 두 단계의 변화량을 더해 전체 지연을 설명할 수 없다.

같은 64개 질의에서 전수 검색 10위 이내에 들어간 이웃은 본측정 6회 합계 원본 3,835/3,840개, 패치 3,837/3,840개였다. 16회 모든 실행에서 물리 인덱스의 11,264개 행 주소가 SQL 표와 일치했다. [본측정 12회](results/timing.csv) · [짝별 차이](results/pairs.csv) · [별도 진단 4회](results/diagnostic.csv) · [진단 트랜잭션 400건](results/diagnostic-transactions.csv) · [전체 집계](results/summary.json) · [원본 소스·라이브러리 지문](results/provenance.json)

## 실행

저장소 루트에서 JDK 21을 가리키는 `JAVA_HOME`, Python 3.9 이상, Docker, 로컬의 같은 모델·논문을 준비한다. 실험 이미지는 [상위 디렉터리의 빌드 스크립트](../build.py)로 만든다.

```sh
./scripts/setup-model.sh
python3 scripts/fetch_corpus.py corpus/ticket-100
./gradlew bootJar

lab=benchmarks/pgvector-page-snapshot/experiment
out=runs/pgvector-native-100
python3 "$lab/run.py" "$out/smoke-final" --smoke
python3 "$lab/run.py" "$out/timing"
python3 "$lab/run.py" "$out/diag" --diag
python3 "$lab/summarize.py" "$out" "$out/tables"
```

`--jar`, `--corpus`, `--model`로 이미 준비한 파일을 재사용할 수 있다. 서비스와 DB는 루프백 주소에서만 접근할 수 있다. 한 회차마다 스크립트가 만든 임시 PostgreSQL 컨테이너·데이터베이스를 사용하고 회차가 끝나면 삭제한다. 중단된 시리즈는 동일한 명령으로 재개한다. 완료된 회차는 재사용하고, 중단된 회차는 새 DB로 시작한다.

## 비교 조건

- 서비스 적재 워커 8개, 모델 호출당 최대 16개, 정렬 범위 128개, 토큰 수 정렬, 384차원 CPU MiniLM, ONNX 내부 스레드 기본값, 청크 256토큰·오버랩 64를 고정한다. 원문 100편의 SHA-256, 10,824개 단락, 11,264개 벡터, 모델 호출 749회, 패딩 자리 221,224개를 확인한다.
- 서비스 마이그레이션이 만든 `passages_embedding_hnsw`를 그대로 유지한다. 코사인 거리, M=16, ef_construction=64는 pgvector 0.8.7 기본값이다. 매번 인덱스 메타페이지의 실제 설정을 읽어 검증한다. 시작 전 원문 한 편과 63개 벡터로 모델·SQL 경로를 예열하고 데이터를 비운다.
- 본측정은 A=원본, B=패치로 총 12회 `ABBA BAAB ABBA` 순서로 실행한다. 별도 진단은 전용 계측 이미지로 총 4회 `ABBA` 순서로 실행한다. 서비스와 DB를 쌍별로 교대한다.

## 측정과 검증

| 지표 | 측정 범위 |
|---|---|
| 전체 적재 시간·처리량 | HTTP 요청 제출 직전부터 100개 티켓의 완료를 확인하기까지다. 상태 조회 간격은 200ms다. 조건별 처리량은 전체 벡터 수를 실제 경과시간 합계(초)로 나눈다. |
| 논문당 임베딩·JDBC 쓰기 | 서비스의 `paper.index.batches`에서 100편의 경과시간을 모아 편당 평균을 구한다. JDBC 쓰기에는 pgvector 삽입, 다른 SQL 인덱스 갱신, 클라이언트 준비 및 SQL 왕복 등이 포함된다. |
| CPU·메모리 | 서비스 프로세스 CPU 사용시간(`ps time`)과 약 1초 간격 JMX 힙·RSS·GC를 기록한다. 별도 Linux PostgreSQL 컨테이너의 cgroup CPU 누적값 차이와 시작·종료 메모리도 기록한다. cgroup 관측 명령의 작은 CPU 비용과 DB 보조 프로세스가 포함된다. |
| 실제 색인 여부 | 완료 후 `pageinspect`로 8KiB 인덱스 페이지를 읽고 pgvector 0.8.7 element tuple의 모든 heap TID를 SQL 표의 `ctid`와 전건 대조한다. 같은 벡터값을 가진 여러 행이 하나의 그래프 노드를 공유할 수 있다. |
| Recall@10 | 버전·단락·위치를 포함한 키의 고정 해시 순서로 64개의 질의 벡터를 고른다. ef_search=64에서 상위 10개 이웃을 전수 검색으로 구한 10번째 거리와 대조한다. 자기 자신을 제외하고 동점은 인정한다. 외부 질문에 대한 답변 정확도는 별도로 측정해야 한다. |
| PostgreSQL 락 | 진단 이미지의 백엔드가 커밋 시 기록한 `PGV_PAGE_PROFILE`만 사용한다. 예열 뒤부터 HTTP 완료까지의 기록을 분리하고, 전수 색인 검사와 Recall 검사는 이후에 수행한다. `held_ns`는 획득 직후부터 해제 호출 직전까지의 보유시간 합이다. `acquire_ns`는 비경합 호출까지 포함한 획득 함수 경과시간 합이다. 락 경합 건수 또는 CPU 대기시간으로 해석할 수 없다. |

물리 페이지 검사는 PostgreSQL 17, pgvector 0.8.7, 8KiB 페이지, little-endian Linux 이미지 기준이다. 다른 형식을 만나면 검증이 실패한다. 모든 실행의 SQL 키·본문·벡터 체크섬, 질의 집합, PostgreSQL 설정과 실제 설치된 `vector.so` 지문을 결과에 포함한다.
