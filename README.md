# PaperShelf

PaperShelf의 목표는 고성능 컴퓨팅(HPC) 논문에서 질문에 답하는 문단을 찾고, 해당 버전의 원문에서 근거를 확인하는 것이다. 예를 들어 “이 MPI 벤치마크는 몇 번 반복했는가?”라는 질문에는 실험 횟수와 함께 그 조건을 설명한 문단을 제시한다.

작업을 접수하면 워커가 로컬 HTML에서 문단을 추출해 PostgreSQL에 저장한다. 논문 ID·버전·문단 번호로 본문과 출처를 조회할 수 있다. MiniLM이 문단 청크를 384차원 벡터로 바꾸고, 검색 API가 상위 청크와 원문 문단을 함께 반환한다.

## 아키텍처

![논문 적재와 질문 검색의 구성](docs/diagrams/architecture.svg)

## 측정 지표

- 색인 처리량(편/s)은 검색 가능해진 고유 논문 수를 전체 적재 시간으로 나눈 값이다. 같은 논문 묶음에서 워커 수와 배치 크기를 각각 바꿔 비교한다.
- 색인 지연 p95(ms)는 논문별 접수부터 색인 공개 커밋까지 걸린 시간의 95백분위수다. 같은 적재 부하에서 비교하며 HTTP `202` 응답 시간은 따로 기록한다.
- 검색 지연 p95·p99(ms)는 질문 임베딩 시작부터 검색 순위 확정까지 걸린 시간의 95·99백분위수다. 같은 질문과 요청 빈도로 색인 병행 여부를 바꾸고, 느려진 구간을 GC 정지·락 대기·DB 연결 대기와 대조한다.
- 정답 문단 재현율(Recall@5, %)은 질문마다 전체 정답 근거 중 상위 5개 결과에 포함된 비율을 구해 평균한 값이다. 같은 정답셋에서 벡터 단독 검색과 벡터·키워드 결합 검색을 비교하고 검색 p95도 함께 기록한다.

실제 논문 100편을 적재해 10,634개 벡터를 검색할 수 있도록 검증했다. 실험에서 만든 색인 스냅샷은 `runs/service-pilot/pilot-100-index.sql.gz`에 있다. 새 실험 DB에 복원하면 원문을 다시 임베딩할 필요가 없다. [복원 방법](benchmarks/service/RESTORE.md) · [실측 결과](benchmarks/README.md) · [전체 실험 설계](docs/hpc-rag-spring-implementation-plan.md)

## 로컬 실행

Java 21과 Docker Compose를 사용한다. 프로젝트 루트에서 실행한다. DB 볼륨을 다시 사용할 때는 처음 설정한 로컬 비밀번호를 사용한다.

```bash
export PAPERSHELF_DB_PASSWORD='choose-a-local-password'
docker compose up -d --wait
./scripts/setup-model.sh
./gradlew test
./gradlew bootRun
```

API는 기본 `http://localhost:8080`, DB는 `127.0.0.1:15433`에서 열린다. 서버 상태는 `GET /actuator/health`로 확인한다. 다른 클라이언트에서 호출하려면 접근 가능한 서버 주소를 사용한다. 현재 API는 로컬 개발용이며 인증을 구성하기 전에는 공개 인터넷에 노출하지 않는다.

## 적재 접수와 조회

예제 manifest에 등록된 원문을 먼저 준비한다. HTML은 로컬에만 보관한다.

```bash
curl -fL https://arxiv.org/html/2508.13397v1 -o corpus/demo-01/2508.13397v1.html
```

manifest 하나를 접수하면 서버가 서로 다른 논문 버전마다 티켓 한 장을 발급한다. 먼저 일을 마친 워커가 다음 논문을 가져간다. 아래 예시에서는 빈 실험 DB에 서버를 연결하고 별도 터미널에서 마지막 명령을 실행한다. 이미 색인된 버전은 임베딩을 건너뛴다. [100편 실험 재현과 티켓 조회](docs/paper-tickets.md) · [논문 목록과 출처](corpus/README.md)

```sh
python3 scripts/fetch_corpus.py corpus/pilot-20
./gradlew bootRun --args='--papershelf.worker-count=4 --papershelf.poll-ms=100'
python3 scripts/bench_ingest.py --corpus-root corpus --shard pilot-20 --out runs/ingest-four.json
```

같은 컴퓨터에서 실행한 서비스의 JVM 메모리와 GC도 측정하려면 적재 명령에 `--jvm-pid <서버_PID>`를 추가한다. [메모리 측정 방법과 지표 단위](docs/jvm-metrics.md)

| 서버 설정 | 기본값 | 영향 |
| --- | --- | --- |
| `papershelf.worker-count` | 1 | 동시에 처리할 수 있는 논문 수. 검색과 티켓 임대 갱신에 사용할 DB 연결도 남겨 둔다. |
| `papershelf.poll-ms` | 1000 | 워커가 다음 티켓을 조회하기까지의 기본 대기(ms). 선점 경합이 이어지면 최대 8배까지 늘어난다. |
| `papershelf.embedding-batch-size` | 16 | 모델에 한 번에 전달하는 청크 수와 JDBC 쓰기 배치 크기 |
| `papershelf.embedding-window-batches` | 8 | 배치 크기 16일 때 논문 안에서 최대 128개 청크를 정렬한 뒤 16개씩 임베딩한다. DB에는 원래 순서대로 쓴다. 4로 설정하면 64개씩 정렬하고, 1로 설정하면 문서 순서대로 임베딩한다. |
| `papershelf.embedding-sort-by` | CHARACTERS | CHARACTERS는 Java 문자열 길이로, TOKENS는 청크에 담긴 모델 입력 토큰 수로 정렬한다. MiniLM의 시작·끝 토큰을 포함한다. |
| `papershelf.chunk.max-tokens` | 256 | 청크 하나의 특수 토큰 포함 최대 길이. 지원 범위는 16~256이다. |
| `papershelf.chunk.overlap-tokens` | 0 | 한 문단 내부에서 인접한 토큰 창에 겹쳐 넣을 토큰 수 |
| `papershelf.chunk.strategy` | AUTO | 기존 문단 이분할은 BISECT, 토큰 단위 고정 창은 WINDOW다. 겹침 효과를 비교할 때 두 실험 모두 WINDOW로 고정한다. |

스크립트로 설치하는 MiniLM 모델은 384차원이다. 서버가 기동할 때 실제 모델 출력 차원, DB 열 차원, 모델·토크나이저 해시, 청킹 설정을 확인한다. V5까지의 DB에는 모델 지문이 없어 기존 벡터는 프로젝트에 고정한 MiniLM과 기본 청커로 생성한 것으로 간주한다. 예전에 다른 모델을 사용했거나 모델·청킹을 바꾸는 경우 새 DB에서 전체 색인을 구축한다. 1,536차원 스키마는 `papershelf.embedding-dimensions=1536`으로 만들 수 있으며, 같은 차원을 출력하는 호환 ONNX 모델과 토크나이저를 `papershelf.model-dir`로 제공해야 한다.

각 묶음은 `corpus/{shardId}/manifest.txt`에 버전이 붙은 arXiv ID를 한 줄에 하나씩 적고, 같은 디렉터리에 `{ID}.html`을 둔다. 현재는 숫자 형식의 arXiv ID를 지원한다. 같은 `runId`와 `shardId`로 재접수하면 같은 작업 ID를 반환한다.

```bash
curl -i http://localhost:8080/ingest \
  -H 'Content-Type: application/json' \
  -d '{"runId":"4c051714-1841-47c7-a265-81d0f8070da4","shardId":"demo-01"}'
```

응답 예시

```http
HTTP/1.1 202 Accepted
Location: /jobs/087b49aa-296c-45c1-a99a-b07ce86f1333
Content-Type: application/json

{"jobId":"087b49aa-296c-45c1-a99a-b07ce86f1333","runId":"4c051714-1841-47c7-a265-81d0f8070da4","shardId":"demo-01","status":"QUEUED"}
```

반환된 `Location`에서 전체 작업의 상태를 조회한다. 모든 티켓이 성공하면 `COMPLETED`가 된다. 한 편이 실패해도 나머지 티켓을 처리하고, 마지막 티켓까지 끝나면 `FAILED`와 처음 기록한 `failedStage`를 반환한다. manifest 자체를 읽을 수 없으면 바로 `FAILED`가 된다. 입력을 고치고 새 `runId`로 접수하면 이미 색인된 버전은 건너뛴다. 워커가 종료되면 마지막 임대 갱신에서 5분 뒤 다른 워커가 해당 논문을 다시 가져갈 수 있다.

```bash
curl http://localhost:8080/papers/2508.13397/versions/1/paragraphs/47
```

예제 원문의 47번 문단은 §4.1에서 실험 반복 횟수와 오차 막대를 설명한다. 응답의 `sourceUri`로 원문을 연다. 없는 문단은 `404`다.

## 질문 검색과 측정

`POST /search`의 `mode`는 기본 `VECTOR` 또는 `HYBRID`다. 별도의 `index` 필드로 `EXACT`(기본)와 `HNSW`를 선택한다. HNSW 경로에서 범위에 맞는 벡터 후보가 20개에 미달하면 정확 검색으로 후보를 보완하고 응답의 `exactFallback`을 설정한다. 실제 접근 경로는 PostgreSQL 플래너가 결정한다. HNSW 인덱스는 저장 시 두 검색 설정 모두에 대해 유지된다. 논문 상세 화면은 `paperId`와 `version`을 함께 보내고, 전체 검색에서는 둘 다 생략한다. 전체 검색은 논문별로 색인이 완료된 가장 높은 버전을 사용한다.

```bash
curl -s http://localhost:8080/search -H 'Content-Type: application/json' \
  -d '{"question":"How many times was each benchmark run?","paperId":"2508.13397","version":1,"mode":"HYBRID"}'
python3 scripts/evaluate.py --out runs/first-comparison
python3 scripts/evaluate.py --gold corpus/pilot-20/queries.json --global-search --index HNSW --out runs/global-hnsw
```

`hits`는 최종 5개, `candidates`는 최대 20개다. 각 항목의 `text`는 청크, `paragraph`는 같은 버전의 원문 문단, `sourceUri`는 인용 위치다. MiniLM 입력 한도는 특수 토큰을 포함해 256이다. 색인 도입 전에 완료한 작업은 새 `runId`로 접수하면 기존 문단에도 벡터가 생긴다.

측정 결과는 지정한 새 디렉터리의 `report.html`과 `summary.csv`에서 본다. `queries.jsonl`은 반복마다 실제 후보와 정답 근거 순위를 남긴다. `evidenceRanks`에서 0은 후보 20개 밖, 6~20은 최종 5개 밖이다. 기본 예제는 논문 한 편·질문 한 개이며, 팀이 작성한 정답셋은 `--gold`로 지정한다.

## 팀 코드 읽기

브랜치와 커밋 작성 예시는 [GitHub 협업 규칙](docs/github.md)에 있다.

1. [IngestionController](src/main/java/io/github/kimgt0128/papershelf/ingest/IngestionController.java)에서 두 HTTP 경로와 `ResponseEntity` 상태·헤더를 본다. [SubmitIngestRequest](src/main/java/io/github/kimgt0128/papershelf/ingest/SubmitIngestRequest.java)와 [IngestJob](src/main/java/io/github/kimgt0128/papershelf/ingest/IngestJob.java)은 요청·응답 필드를 정의하는 Java 21 `record`다.
2. [IngestJobStore](src/main/java/io/github/kimgt0128/papershelf/ingest/IngestJobStore.java)는 접수와 조회 SQL을 소유한다. DB 유일 제약과 `ON CONFLICT`가 중복 접수를 처리한다. 스키마는 [Flyway 마이그레이션](src/main/resources/db/migration/V1__create_ingest_jobs.sql)에 있다.
3. [StageLoggingAspect](src/main/java/io/github/kimgt0128/papershelf/logging/StageLoggingAspect.java)는 Spring 빈의 `@LogStage` 메서드가 호출되면 콘솔에 JSON 한 줄을 남긴다. 첫 적용 지점은 `IngestJobStore.submit()`이다. `message`는 `stage.completed` 또는 `stage.failed`이고, 공통 필드는 `stage`와 `elapsed_ms`다. 실패에는 `error_type`도 있다. 인자와 반환값은 기록하지 않는다.
4. [IngestionApiTest](src/test/java/io/github/kimgt0128/papershelf/ingest/IngestionApiTest.java)는 접수·조회·중복·오류 응답을 검증한다. [StageLoggingAspectTest](src/test/java/io/github/kimgt0128/papershelf/logging/StageLoggingAspectTest.java)는 로그를 남겨도 반환값과 예외가 호출자에게 그대로 전달되는지 확인한다.

`stage.completed`는 동기 메서드가 반환된 시점을 뜻한다. 향후 `paper.published`는 색인이 검색 가능해진 DB 커밋 이후에 별도 이벤트로 기록한다. 비동기 작업을 도입할 때는 워커에서 실제로 실행하는 단계에 `@LogStage`를 붙인다.
