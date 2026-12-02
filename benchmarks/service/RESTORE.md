# 논문 100편 검색 인덱스 복원

로컬 파일 `runs/service-pilot/pilot-100-index.sql.gz`에는 논문 버전 100개, 원문 문단 10,122개와 384차원 벡터 10,634개가 들어 있다. PostgreSQL은 복원 시 기존 HNSW·키워드 인덱스에 행을 추가한다. 저장한 벡터를 그대로 사용하므로 문서 임베딩을 다시 계산할 필요가 없다. 독립 DB로 복원해서 세 테이블의 모든 열과, 쿼리 벡터 3개에 대한 정확 검색 상위 5개 이웃이 원본과 일치하는지 확인했다. [스냅샷 해시와 검증 결과](results/index-snapshot.json)

## 새 DB에 복원하기

프로젝트 루트에서 실행한다. Java 21, Docker Compose, gzip과 프로젝트용 DB 비밀번호가 필요하다. 아래 명령은 Compose PostgreSQL 인스턴스에 실험용 DB를 하나 새로 만든다. `createdb`가 같은 이름의 기존 DB를 보고하면 새로운 이름을 선택한다. 모델과 토크나이저를 준비하고 서버를 한 번 기동하면 Flyway가 테이블과 인덱스를 만들고 서비스가 모델·청킹 설정을 기록한다.

```bash
docker compose up -d --wait
docker compose exec -T db createdb -U papershelf papershelf_restore_100
./scripts/setup-model.sh
export SPRING_DATASOURCE_URL="jdbc:postgresql://127.0.0.1:${PAPERSHELF_DB_PORT:-15433}/papershelf_restore_100"
./gradlew bootRun --args='--server.address=127.0.0.1 --server.port=18080 --papershelf.worker-enabled=false'
```

다른 터미널에서 `/actuator/health`가 `UP`이면 압축 파일을 검증하고 복원한다. 스냅샷은 기본 MiniLM 모델과 토크나이저, BISECT 청킹 256토큰, 중첩 0을 사용한다. 복원 트랜잭션은 데이터를 넣기 전에 대상의 모델·청킹 지문과 세 테이블의 빈 상태를 확인한다. 저장된 행 수까지 확인한 뒤 커밋한다.

```bash
curl -fsS http://127.0.0.1:18080/actuator/health
set -o pipefail
archive=runs/service-pilot/pilot-100-index.sql.gz
gzip -t "$archive" && gzip -dc "$archive" | docker compose exec -T db \
  psql -Xq -U papershelf -d papershelf_restore_100 -v ON_ERROR_STOP=1
docker compose exec -T db psql -X -U papershelf -d papershelf_restore_100 -c \
  'SELECT (SELECT count(*) FROM paper_versions) AS papers, (SELECT count(*) FROM paper_paragraphs) AS paragraphs, (SELECT count(*) FROM passages) AS vectors;'
curl -fsS http://127.0.0.1:18080/search -H 'Content-Type: application/json' \
  -d '{"question":"MPI_Allreduce","mode":"VECTOR","index":"HNSW"}'
```

## 새 스냅샷 내보내기

호스트에 설치한 `psql`이 사용할 접속 정보를 설정한다. 비밀번호는 프로젝트의 기존 환경변수나 `.pgpass`를 통해 제공한다. 아직 존재하지 않는 출력 파일 경로를 지정한다.

```bash
export PGHOST=127.0.0.1 PGPORT="${PAPERSHELF_DB_PORT:-15433}" PGDATABASE=papershelf PGUSER=papershelf
PGPASSWORD="$PAPERSHELF_DB_PASSWORD" python3 scripts/export_index.py --expect-papers 100 runs/my-index.sql.gz
```

내보내기는 하나의 읽기 전용 `REPEATABLE READ` 트랜잭션에서 논문 버전, 원문 문단, 청크·벡터를 읽는다. 키워드 열은 복원 대상의 생성 열 식으로 계산한다. 작업 이력은 스냅샷에 포함하지 않는다. 압축 파일은 논문 텍스트를 포함하므로 로컬 `runs/` 경로에 보관한다.
