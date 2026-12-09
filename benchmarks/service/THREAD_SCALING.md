# 300편의 실제 적재 시간 비교

`thread_scaling.py`는 이미 빌드한 서비스 JAR에 HTTP로 적재를 요청하고 모든 작업이 `COMPLETED`가 될 때까지 시간을 잰다. 각 조건에서 JVM을 새로 기동하고 예열한 뒤 실험 DB의 데이터 행을 비운다. 모델 호출과 JDBC만 따로 실행하는 시뮬레이션은 사용하지 않는다.

고정 설정은 로컬 all-MiniLM-L6-v2 384차원, WINDOW 청크 최대 256토큰·오버랩 64, 임베딩 배치 16, 길이 정렬 윈도 4배치, Hikari 풀 10, JVM 초기 힙 512MiB·최대 4GiB다. HNSW 인덱스를 유지하며 실제 PostgreSQL에 삽입한다. 기동·예열은 측정에서 제외한다.

실험 전용 Docker 컨테이너 `papershelf-thread-bench-300-20261202`가 필요하다. `papershelf.task=thread-benchmark` 라벨, DB/사용자 `papershelf`, 호스트 포트 `127.0.0.1:25434`를 사용한다. 서비스 포트는 `127.0.0.1:28092`다. 스크립트는 이 컨테이너의 `passages`, `paper_paragraphs`, `paper_versions`, `ingest_jobs`를 실행마다 비운다. 실험용 컨테이너 이름·라벨을 다른 DB에 붙이지 않는다.

1. Java 21에서 `./gradlew --no-daemon bootJar`를 실행하고 `models/minilm/model.onnx`, `tokenizer.json`을 준비한다.
2. 버전을 고정한 서로 다른 논문 300편의 `manifest.txt`와 실제 HTML을 준비한다. 원문 토큰 수는 예상치에 맞춰 자르지 않는다.
3. `scripts/shard_corpus.py`로 30개 고정 샤드를 만든다. 예열에는 첫 논문 한 편을 쓰고 예열 직후 DB를 비운다.
4. 생산 코드와 같은 파서·토크나이저·청커로 실제 토큰과 청크를 집계한다.

저장한 300편을 재현하려면 저장소 루트에서 다음을 실행한다. `JAVA_HOME`은 JDK 21 경로, `PAPERSHELF_DB_PASSWORD`는 새 실험 DB에 쓸 암호로 설정한다. macOS에서 호스트 CPU·메모리도 수집한다.

```sh
run=runs/thread-scaling-300-20261202
mkdir -p "$run/corpus-300"
cp benchmarks/service/results/worker-scaling/{manifest.txt,inventory.csv} "$run/corpus-300/"
python3 scripts/fetch_corpus.py "$run/corpus-300"
python3 scripts/shard_corpus.py "$run/corpus-300" "$run/shards" --shards 30
mkdir "$run/shards/warmup"
head -n 1 "$run/corpus-300/manifest.txt" > "$run/shards/warmup/manifest.txt"
python3 scripts/fetch_corpus.py "$run/shards/warmup" --reuse-shard "$run/corpus-300"
sh scripts/setup-model.sh
./gradlew bootJar
cp build/libs/papershelf-0.0.1-SNAPSHOT.jar "$run/measured-app.jar"
export PAPERSHELF_BENCH_JAR="$PWD/$run/measured-app.jar"
docker run -d --name papershelf-thread-bench-300-20261202 --label papershelf.task=thread-benchmark \
  -p 127.0.0.1:25434:5432 -e POSTGRES_DB=papershelf -e POSTGRES_USER=papershelf \
  -e POSTGRES_PASSWORD="$PAPERSHELF_DB_PASSWORD" pgvector/pgvector:pg17
```

[기존 300편 측정값](results/worker-scaling/trials.csv)은 티켓 도입 전 서비스에서 얻었다. 당시 10편 묶음 하나를 워커 하나가 끝까지 처리했다. 현재 서비스는 묶음 안에서도 논문별 티켓을 발급한다. `cpu_100.py --paper-tickets`는 100편을 각각 별도의 HTTP 작업으로 제출하는 과거 비교 조건이다. 서비스 내부 티켓을 켜고 끄는 옵션은 아니다.

```sh
./gradlew --no-daemon -q profileWorkload \
  --args='runs/thread-scaling-300-20261202/corpus-300 runs/thread-scaling-300-20261202/token-profile.csv'

python3 -B benchmarks/service/thread_scaling.py \
  --out runs/thread-scaling-300-20261202/measured \
  --corpus runs/thread-scaling-300-20261202/corpus-300 \
  --shards-root runs/thread-scaling-300-20261202/shards \
  --java-home "$JAVA_HOME" \
  --workers 1,2,4,8,16 --repeats 1

python3 -B benchmarks/service/report_thread_scaling.py \
  runs/thread-scaling-300-20261202 \
  --image ../doc/RAG/worker-scaling-300.png
```

출력 디렉터리는 새 경로여야 한다. `trials.csv`, 실행별 JSON/로그, `settings.json`을 보존한다. 기본 실행 순서는 `1,4,16,2,8`이며 한 번씩 측정한다. `--repeats`를 늘리면 순서를 회전하지만 그래프 스크립트는 이번 5개 단일 실행 전용이다.

보고서 생성은 논문 300편, 정확한 청크 수, 모든 작업의 완료, 중복 없는 키, 같은 벡터 체크섬·인덱스 설정, 원문 manifest 해시를 확인한 뒤 진행한다. `validation.json`과 `report.md`를 남긴다. 그래프에는 오차 막대 없이 각 실행값을 표시한다.

한 번의 실행으로 최적 워커 수를 확정하지 않는다. OS 파일 캐시를 비우지 않으며 실행 순서와 열 상태의 영향이 남는다. 별도의 부하 테스트를 같은 컴퓨터에서 동시에 돌리지 않는다. 검색 품질이나 검색 응답시간은 이 실험의 측정 항목에 포함되지 않는다.

### DB 호출이 겹친 시간 확인

서비스 JAR을 다시 빌드하고 위 측정 명령에 `--db-trace`와 새 `--out` 경로를 지정한다. 다른 실험 컨테이너를 쓰려면 `PAPERSHELF_BENCH_CONTAINER`로 이름을 지정한다. 드라이버는 라벨과 호스트 포트 매핑을 확인한 뒤 그 컨테이너의 실험 테이블을 비운다.

실행별 로그의 `passage.jdbc.batch` 이벤트는 `passages` INSERT 배치의 행 수와 같은 JVM 시계에서 잰 시작·종료 시각을 담는다. 실행별 JSON의 `jdbcIntervals.sumMs`는 모든 호출 시간의 합, `unionMs`는 하나 이상의 JDBC 호출이 진행 중이던 구간을 겹침 없이 합친 시간이다. 두 값에는 드라이버와 DB 응답 대기가 포함된다. 문단 테이블 저장과 트랜잭션 커밋은 이 타이머 밖에서 일어난다. 배치 로그 합계와 기존 논문별 계측값은 예열을 제외하고 대조한다.

`resourceSamples[].pgActivity`는 약 1초 간격으로 실험 서비스 연결만 조회해 세션 상태, 작업 종류, PostgreSQL의 `wait_event_type`과 `wait_event`를 기록한다. `idle in transaction`은 트랜잭션 도중 DB가 클라이언트의 다음 요청을 기다리는 상태다. 짧은 대기는 표본 사이에 발생할 수 있다. Hikari 연결 풀 대기는 별도 지표 `hikaricp.connections.pending`으로 확인한다. 진단 실행에는 배치별 로그와 더 잦은 상태 조회의 비용이 포함된다.
