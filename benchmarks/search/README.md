# pgvector 검색 실행 계획 검증

프로젝트 루트에서 Python 3와 `psql`로 실행한다. pgvector를 설치한 실험용 PostgreSQL의 접속 정보를 `PGHOST`, `PGPORT`, `PGDATABASE`, `PGUSER`, `PGPASSWORD`로 지정한다. 실행 계정에는 실험 스키마 생성 권한이 필요하다. 스크립트는 한 트랜잭션에서 임시 스키마를 만들고 마지막에 롤백한다.

```sh
python3 benchmarks/search/verify_plans.py
```

논문 48편의 두 버전에 각각 384차원 합성 벡터 80개를 넣는다. 총 7,680개다. 서비스가 사용하는 `src/main/resources/search/passages.sql`에 대해 `EXPLAIN ANALYZE`를 실행하고 실제로 읽은 인덱스와 반환 결과를 검사한다. 매 실행 시 JSON을 출력한다. 이번 실행의 기록은 [plans.json](plans.json)에 있다.

| 요청 | 확인하는 결과 |
|---|---|
| 전체 정확 검색 | 최신 버전에서 후보 20개를 반환하며 HNSW 스캔을 실행하지 않는다. |
| 전체 HNSW 검색, `ef_search=80` | HNSW 인덱스를 읽고 정확 검색 폴백 없이 최신 버전의 후보 20개를 반환한다. |
| 논문 한 편의 과거 버전 지정 | 해당 논문의 지정 버전에서 후보 20개를 반환한다. PostgreSQL은 데이터 분포에 따라 기본 키 인덱스도 선택할 수 있다. |
| 전체 HNSW 검색, `ef_search=1` | 반복 스캔을 끄고 후보 부족을 유도한다. 정확 검색 폴백이 반환한 20개 ID와 순위가 정확 검색 기준과 일치해야 한다. |

PostgreSQL 18.6 기반 PGlite와 pgvector 0.8.7에서 확인했다. 실행 계획은 DB 버전, 통계, 설정에 따라 달라질 수 있다. 목표는 검색 동작의 재현이며 운영 처리량과 락 대기 시간은 네이티브 PostgreSQL에서 측정해야 한다.

## 차원과 인덱스 프로필

같은 엔진에서 Spring Boot 애플리케이션과 Flyway 마이그레이션을 별도 DB로 검증했다. [profile-checks.json](profile-checks.json)에 측정한 열 차원과 기동 결과를 기록했다.

- 빈 DB에서 1536차원을 설정하면 V7이 `vector(1536)` 열과 HNSW 인덱스를 만든다. SQL로 넣은 벡터의 실제 길이는 1536이었다. 기본 MiniLM을 연결하면 모델 출력이 384차원이어서 앱 기동을 거부한다.
- 384차원 벡터가 있는 V6 DB에서 1536차원을 지정하면 V7이 중단되고 기존 행과 열 차원이 보존된다.
- 같은 V6 DB에서 기본 384차원 MiniLM 설정으로는 기동한다. 이후 청크 중첩을 0에서 64로 바꾸거나 토크나이저 파일의 체크섬을 바꾸면 기동을 거부하고 기존 프로필을 유지한다.
