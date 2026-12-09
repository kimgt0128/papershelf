# 논문 100편을 티켓으로 적재하기

manifest 하나에 논문 A와 B가 있으면 워커 두 개가 각각 한 편씩 처리할 수 있다. 한 편의 HTML 읽기, 문단 저장, MiniLM 임베딩과 pgvector 쓰기는 그 티켓을 가져간 워커가 맡는다. `worker-count=4`는 논문을 최대 네 편 동시에 처리한다는 뜻이다.

## 팀원 환경에서 실행하기

Java 21, Docker Compose, Python 3을 준비한다. 저장소 루트에서 아래 명령을 실행한다. 기존 색인과 분리하기 위해 전용 Compose 프로젝트와 DB 포트를 사용한다.

```sh
export PAPERSHELF_DB_PASSWORD='local-tickets'
export PAPERSHELF_DB_PORT=25483
docker compose -p papershelf-tickets up -d --wait
./scripts/setup-model.sh
python3 scripts/fetch_corpus.py corpus/ticket-100
./gradlew bootRun --args='--server.port=28183 --papershelf.worker-count=4 --papershelf.poll-ms=100 --papershelf.embedding-batch-size=16 --papershelf.embedding-window-batches=4 --papershelf.chunk.strategy=WINDOW --papershelf.chunk.max-tokens=256 --papershelf.chunk.overlap-tokens=64'
```

위 명령은 기존 티켓 실험의 정렬 범위인 64개 청크를 사용한다. 128개 청크로 비교하려면 `--papershelf.embedding-window-batches=8`로 실행한다. 두 조건 모두 모델에는 최대 16개씩 전달한다.

128개 범위에서 정렬 기준을 비교할 때는 `--papershelf.embedding-sort-by=CHARACTERS`와 `--papershelf.embedding-sort-by=TOKENS`를 각각 새 실험 DB에서 실행한다. `paper.index.batches` 로그 한 건은 논문 한 편을 나타낸다. `model_calls`는 모델 호출 횟수, `input_tokens`는 실제 토큰 합이다. `model_input_slots`는 각 호출에서 가장 긴 청크의 토큰 수에 그 호출의 청크 수를 곱해 합산한 값이다. 여기서 실제 토큰 합을 빼면 패딩 자리 수인 `padding_slots`가 된다.

[`manifest.txt`](../corpus/ticket-100/manifest.txt)는 실험에 쓴 100개 버전을 고정한다. 다운로드 스크립트는 [원문 목록](../corpus/ticket-100/inventory.csv)의 SHA-256과 HTML을 대조한다. 원문을 이미 모아 두었다면 `--reuse-shard <HTML이_있는_디렉터리>`를 덧붙인다.

별도 터미널에서 한 번 접수한다. 스크립트가 `POST /ingest`의 작업 ID로 `GET /jobs/{jobId}`를 조회하고, 첫 요청부터 전체 완료 확인까지의 초를 새 JSON 파일에 쓴다.

```sh
python3 scripts/bench_ingest.py --base http://127.0.0.1:28183 \
  --corpus-root corpus --shard ticket-100 --out runs/ticket-100.json
```

결과에서 `manifestVersions=100`, `completed=true`와 `jobs[0].jobId`를 확인한다. 같은 DB에서 새 작업을 접수하면 이미 색인된 버전은 임베딩을 건너뛴다. 전체 적재 시간을 다시 잴 때는 새 Compose 프로젝트 이름과 빈 DB 볼륨을 사용한다. 서버 종료 후 `docker compose -p papershelf-tickets stop`으로 실험 DB를 멈춘다.

각 실험의 힙·RSS·GC를 같이 기록하려면 적재 명령에 `--jvm-pid <서비스_PID>`를 추가한다. [JVM 메모리 측정과 그래프](jvm-metrics.md)

## 티켓의 상태와 재시도 확인하기

첫 번째 워커가 manifest를 읽고 고유한 논문 버전마다 티켓을 만든다. 이 단계는 한 DB 트랜잭션으로 끝난다. 같은 `runId`와 `shardId`로 접수하면 기존 작업 ID를 돌려준다. 티켓 번호는 큐에 들어간 순서를 나타내며 여러 워커의 완료 순서는 달라질 수 있다.

DB를 시작한 터미널에서 아래 명령을 실행하고, 출력 JSON의 작업 ID로 상태별 티켓 수를 조회한다.

```sh
docker compose -p papershelf-tickets exec db psql -U papershelf -d papershelf
```

```sql
\prompt 'jobId: ' job_id
SELECT status, count(*) FROM ingest_paper_tickets
WHERE job_id = :'job_id' GROUP BY status ORDER BY status;

SELECT ticket_id, paper_key, failed_stage FROM ingest_paper_tickets
WHERE job_id = :'job_id' AND status = 'FAILED' ORDER BY ticket_id;
```

워커는 PostgreSQL의 `FOR UPDATE SKIP LOCKED`로 다른 워커가 잠근 후보를 지나 다음 티켓을 가져간다. 정상 처리 중인 티켓은 5분간 그 워커에 임대되며, 워커는 1분마다 임대를 갱신한다. 워커가 중단되면 만료된 티켓을 다시 선점할 수 있다. 이전 소유자의 뒤늦은 완료 통지는 새 소유자의 결과를 덮어쓰지 않는다.

### 지수 백오프가 작동하는 조건

워커가 아무 작업도 선점하지 못하면, DB에서 선점 대상이 보이는데 모두 잠겨 있는지 확인한다. 이 경우와 DB가 선점 중 잠금 충돌을 보고한 경우에만 해당 워커의 재시도 간격을 늘린다. 동시 재시도를 줄이기 위해 매번 범위 안에서 무작위 대기 시간(지터)을 고른다.

| 직전 조회 결과 | 기본 간격 100ms일 때 다음 대기 |
| --- | ---: |
| 티켓 처리 완료 또는 빈 큐 | 100ms |
| 첫 번째 연속 경합 | 101~200ms |
| 두 번째 연속 경합 | 201~400ms |
| 세 번째 이후 연속 경합 | 401~800ms |

티켓을 가져가거나 큐가 비면 해당 워커의 연속 경합 횟수는 0으로 돌아간다. 실제 대기 설정값은 서버 인자 `--logging.level.io.github.kimgt0128.papershelf.ingest=DEBUG`를 추가한 뒤 `ingest.claim.backoff` 로그의 `retry_delay_ms`에서 확인한다. HTML 읽기나 임베딩 오류는 해당 티켓의 `failed_stage`에 기록한다.

## 기존 DB를 업그레이드할 때

기존 워커를 중지한 뒤 새 서버를 시작한다. Flyway V8이 티켓 테이블을 추가한다. 대기 중인 기존 작업은 첫 조회 때 티켓으로 나뉘고, 이전 워커가 처리하다 멈춘 작업은 기존 5분 임대가 만료되면 복구된다. 이미 색인된 논문 버전은 재사용한다. 완료·실패한 과거 작업의 상태와 조회 주소는 유지된다.

## 100편 실행 결과와 경합 검증

이 구현은 빈 DB에 100편을 한 요청으로 접수해 **90,728ms**에 완료했다. 워커 4개가 티켓 100장을 완료했고, 문단 10,824개와 벡터 11,264개를 저장했다. 벡터 체크섬 `b6eb2917fc07e108d76f06f172b9e987`는 이전 두 실험과 같았다. 이 실행은 별도 예열 없이 1회 측정했다. [HTTP 접수·완료 기록](../benchmarks/service/results/paper-tickets-100.json)

별도 검증에서 PostgreSQL 연결 하나가 복구 대상 티켓 한 장을 4초간 잠갔다. 워커 4개의 첫 재시도 설정값은 137~169ms, 두 번째는 201~311ms, 세 번째 이후는 402~776ms였다. 잠금을 푼 뒤 같은 티켓이 완료됐고 남은 티켓 수는 0이었다.

## 이전 실험과 비교할 때

동일한 100편, CPU MiniLM 384차원, 워커 4개, 배치 16개, 청크 256토큰, 오버랩 64, HNSW에서 기존 서버에 10편짜리 요청 10개를 보내면 94,580ms, 한 편짜리 요청 100개를 보내면 91,540ms가 걸렸다. 각 조건은 1회 측정했고 두 경우 모두 벡터 11,264개를 저장했다. 두 실행 모두 고정 100ms 폴링을 사용했다. 이 비교가 보여주는 것은 배정 단위를 바꾼 관측값이며, 지수 백오프의 성능 효과는 따로 측정해야 한다.
