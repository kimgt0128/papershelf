# PostgreSQL에서 새 HNSW 이웃 후보의 거리 계산을 페이지 락 밖으로 옮기기

논문을 적재할 때 pgvector는 새 벡터 X의 이웃이 될 기존 후보 B를 디스크 인덱스에서 읽는다. 기존 코드는 **B가 들어 있는 PostgreSQL 페이지에 공유 락을 잡은 채 X와 B 사이의 거리를 계산**한다. 변경 코드는 B에서 필요한 정보와 벡터를 먼저 복사하고 페이지 락과 핀을 반납한 뒤 거리를 계산한다. 여러 읽기는 원래 동시에 가능하다. 이번 실험이 확인할 가설은 같은 페이지를 쓰려는 백엔드가 그동안 기다리는 비용이 줄어드는지다. [네이티브 패치](snapshot.patch) · [100편 서비스 실험](experiment/README.md)

## 적용 위치와 데이터 수명

- pgvector **v0.8.7**의 C 함수 `HnswSearchLayer`가 디스크에서 새 이웃을 찾을 때만 `HnswLoadElementImpl`에 `inserting && skipElement == NULL`을 넘긴다. 실제 거리 계산에 사용할 질의 벡터가 있을 때 복사를 실행한다. 서비스에서 빈 인덱스에 벡터를 반복 INSERT하는 경로다. CREATE INDEX 중 그래프가 메모리에서 디스크로 넘어가 같은 삽입 루틴을 사용하면 그 구간에도 적용된다. [공식 pgvector 원본](https://github.com/pgvector/pgvector/blob/f37c13f68b57d2c3472b2214fbcff699d6d34876/src/hnswutils.c)
- 일반 KNN SELECT는 `inserting=false`이며 VACUUM의 기존 노드 수선은 `skipElement`를 전달한다. 이 둘과 메모리 내부 그래프, 최초 진입점 읽기, 역방향 연결 갱신은 기존 거리 계산을 따른다. NULL 질의와 거리 계산이 필요 없는 직접 읽기도 원래 분기를 사용한다.
- 공유 락 안에서 삭제 표시를 먼저 확인한 뒤, 튜플 헤더의 레벨·버전·삭제 플래그·힙 TID 목록·이웃 튜플 위치를 같은 시점의 데이터로 복사한다. `datumCopy`는 벡터의 가변 길이 데이터 전체를 백엔드 메모리에 복사한다. 이후 페이지를 다시 읽지 않는다. 락 해제 뒤 헤더를 읽는 함수의 `loadVec`는 false라서 스택 헤더에 있는 벡터 필드를 역참조하지 않는다.
- 후보가 거리 기준을 통과하면 임시 벡터의 소유권을 그 요소로 넘기고, 탈락하면 즉시 `pfree`한다. 원본의 “Avoid any allocations if not adding” 주석은 변경 뒤에는 **거리 기준을 통과하기 전 HNSW 요소를 만들지 않는다**는 뜻이다. 탈락한 후보도 헤더와 벡터 복사 비용을 낸다. 384차원 float32 벡터 좌표만 후보당 1,536바이트이며 가변 길이 헤더와 메모리 할당 비용은 별도다.
- VACUUM이 지웠거나 재사용한 튜플을 검출하는 삭제·버전 확인, HNSW 스캔·갱신 락, 이웃 목록 쓰기는 그대로다. 이후 이웃을 읽을 때도 원본 코드가 기대한 버전·목록 길이 검사를 수행한다.

## 같은 원본으로 이미지 만들기

Docker, Git, POSIX `patch`, Python 3.9 이상이 필요하다. 이 디렉터리에서 실행한다.

```sh
python3 build.py
python3 verify.py correctness.json
```

빌드 스크립트는 공식 태그 `v0.8.7`이 커밋 `f37c13f68b57d2c3472b2214fbcff699d6d34876`인지 확인하고, 그 커밋의 내용만 추출한다. 이미 받은 Git 저장소를 사용하려면 `--source 경로`를 지정한다. 베이스는 이전 실험과 같은 PostgreSQL 17.11 이미지이며 다이제스트는 `sha256:7d0a41464797aeb9862dfdc0bbf1526b82cfd324cdd8036df19e3545f4a9ccb8`이다. 네 이미지 모두 같은 로컬 컴파일러 이미지와 `make -j4 OPTFLAGS=""`를 쓴다. 최종 이미지에는 빌드한 공유 라이브러리, LLVM 비트코드 등 `make install`의 산출물을 설치한다. 교체된 버전은 컨테이너 내 `/usr/lib/postgresql/17/lib/vector.so`의 SHA-256으로 확인한다. [두 빌드 단계](Dockerfile) · [컴파일러 환경](Dockerfile.toolchain)

| 이미지 접두사 `papershelf/pgvector-page-snapshot:0.8.7-` | 포함한 변경 |
|---|---|
| `upstream` | 공식 소스 그대로 빌드한 본측정 비교군 |
| `snapshot` | INSERT 후보의 페이지 락을 일찍 푸는 본측정 패치 |
| `upstream-diag` | 공식 거리 계산과 후보별 페이지 락 시간 계측 |
| `snapshot-diag` | 같은 후보·같은 계측을 적용한 복사 패치 |

## 진단 지표 읽기

진단 빌드는 실제 변경 대상인 디스크 INSERT 후보에만 타이머를 걸고, 트랜잭션이 끝날 때 작업한 PostgreSQL 백엔드가 한 줄로 합계를 남긴다. 해당 트랜잭션에 후보가 하나도 없으면 로그를 쓰지 않는다. `loads`는 공유 락 반환까지 완료한 대상 후보의 횟수다. `distance_calls`는 거리 계산이 필요한 해당 후보에 진입한 횟수다. 같은 후보를 다시 방문하면 호출마다 센다.

```text
PGV_PAGE_PROFILE loads=N distance_calls=N acquire_ns=N held_ns=N
```

`acquire_ns`는 `LockBuffer(..., BUFFER_LOCK_SHARE)` 호출 전부터 반환 직후까지의 누적 나노초다. 경합 없이 바로 획득한 경우의 호출·시계 비용도 포함한다. `held_ns`는 획득 직후부터 `UnlockReleaseBuffer` 직전까지의 누적 나노초다. 횟수가 다르면 나누어 후보당 ns도 비교한다. 다른 백엔드가 기다린 독점 락 시간과 이 페이지 락 때문에 CPU가 멈춘 시간은 이 측정으로 분리할 수 없다. 이 합계는 백엔드 간에 겹칠 수 있고, 타이머 자체의 비용도 있다. 서비스 전체 시간은 별도로 진단 코드를 넣지 않은 이미지에서 측정한다. [계측 코드](page_profile.h)

## 정확성 검증

`verify.py`는 조건별로 네트워크와 포트 노출이 없는 임시 PostgreSQL을 시작한다. 인덱스를 먼저 만들고 INSERT한 뒤 `vector`, `halfvec`, `sparsevec`, `bit` 연산자 클래스에서 강제 HNSW 실행 계획을 확인한다. 같은 질의의 상위 10개 거리를 순차 스캔과 대조하고 동점은 허용한다. 작은 테스트 데이터에서는 `hnsw.ef_search=1000`으로 고정한다. 이어 별도 세션에서 SELECT·UPDATE·DELETE·INSERT·VACUUM을 실행하고, 공간 재사용을 포함한 결과와 동일 벡터를 가진 여러 행의 힙 TID를 검증한다. 같은 데이터라도 동시 실행 순서까지 모두 열거한 검증은 아니다. [검증 스크립트](verify.py)
