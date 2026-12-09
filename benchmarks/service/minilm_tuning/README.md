# 논문 100편으로 측정한 MiniLM 적재 성능

**글자 수 대신 토큰 수가 비슷한 청크를 한 배치로 묶자 같은 100편을 적재하는 시간이 1·2·4·8워커에서 모두 줄었다. 8워커에서는 30,926 → 28,159ms(−8.95%)였다.** 이 조건에서 ONNX 내부 스레드를 기본값에서 4개로 지정하자 별도 6쌍 모두 느려졌고, 평균 27,607 → 39,844ms(+44.32%)였다. 두 표의 기본값은 각각 같은 실험에서 함께 측정한 비교군이다.

| 적재 워커 | 글자 수 정렬(ms) | 토큰 수 정렬(ms) | 전체 시간 변화 | 처리량 변화(벡터/초) |
|---:|---:|---:|---:|---:|
| 1 | 80,516 | 74,361 | −7.65% | 139.90 → 151.48 |
| 2 | 52,545 | 48,879 | −6.98% | 214.37 → 230.45 |
| 4 | 40,744 | 35,766 | −12.22% | 276.46 → 314.94 |
| 8 | 30,926 | 28,159 | −8.95% | 364.23 → 400.01 |

정렬 기준별로 2회씩 실행하고 두 번째는 순서를 뒤집었다. 모델 입력에 맞춰 덧붙인 빈자리(패딩)가 **391,612 → 221,224개(−43.51%)**로 줄었다. 16회 모두 실제 입력 토큰은 1,080,501개, 모델 호출은 749회였다. [실행별 CSV](results/token-sort-trials.csv) · [워커별 차이](results/token-sort-by-workers.csv)

![워커별 전체 적재 시간과 처리량](results/token-sort-throughput.png)

| 8워커 · 토큰 수 정렬 | ONNX 기본값 | ONNX 내부 4개 | 변화 |
|---|---:|---:|---:|
| 100편 적재 평균 | 27,607ms | 39,844ms | +12,237ms (+44.32%) |
| 전체 적재 처리량 | 408.01벡터/초 | 282.70벡터/초 | −30.71% |
| 벡터당 JVM 프로세스 CPU | 35.645 CPU-ms | 35.694 CPU-ms | +0.14% |

적재 워커는 논문 티켓을 맡는 Java 작업 스레드다. ONNX 내부 스레드는 이 워커들이 함께 사용하는 임베딩 모델의 연산을 나눠 맡는다. 내부 스레드 4개에서는 같은 벡터를 만드는 데 든 서비스 CPU 시간은 비슷했지만, 작업을 동시에 실행한 코어 수가 줄어 적재가 늦어졌다. 별도 진단에서는 4→8워커에서 논문당 모델 호출 시간이 748ms 늘었고, 그중 739ms(98.9%)가 ONNX 실행 구간에서 늘었다. 이 진단은 워커별 1회로, 동일 CPU에서 반복할 때의 변동은 본측정 표를 참고한다. [ONNX 12회 CSV](results/intra-op-trials.csv) · [단계별 진단 CSV](results/stages-4-to-8.csv)

![ONNX 내부 스레드 설정별 전체 시간과 벡터당 CPU](results/intra-op-time-and-cpu.png)

## 같은 조건으로 재현하기

Apple Silicon macOS, JDK 21, Docker, Python 3.9 이상 및 NumPy를 사용한다. `clang`과 macOS SDK는 Xcode Command Line Tools에 들어 있다. macOS의 `sample` 및 Darwin 스레드 프로브는 별도 진단에서 사용한다. 당시 장비는 Apple M5 Pro(논리 코어 18개, RAM 24GiB)였다. Git 기준점과 모델·토크나이저·입력·DB 이미지 해시는 함께 보관했다. [실행 환경](results/environment.json)

저장소 최상위에서 `JAVA_HOME`을 사용할 JDK 21 경로로 지정한다. 다음 명령은 버전이 고정된 원문 100편과 모델을 내려받고 각각 SHA-256을 확인한다. 이미 내려받은 원문이 있으면 `fetch_corpus.py`의 `--reuse-shard`에 그 폴더를 지정할 수 있다.

```sh
python3 -m venv runs/minilm-venv
. runs/minilm-venv/bin/activate
python -m pip install numpy
sh scripts/setup-model.sh
python scripts/fetch_corpus.py corpus/ticket-100
./gradlew bootJar
suite=benchmarks/service/minilm_tuning
```

먼저 정렬 비교를 실행한다. 128개 청크 범위에서 비슷한 길이끼리 골라 최대 16개씩 모델에 넣는다. 논문 목록, 청크 상한 256토큰, 오버랩 64토큰, 임베딩 384차원과 pgvector HNSW는 공통이다. 실행마다 별도 DB와 새 서비스 JVM으로 논문 한 편을 예열하고 테이블을 비운 뒤, HTTP 요청부터 100편 완료 확인까지 잰다. 처리량은 완료 벡터 총수를 전체 경과시간 합(초)으로 나눈다. JMX는 프로세스 CPU, 힙·비힙, GC를 기록하며 RSS는 운영체제에서 읽는다.

```sh
python "$suite/token_sort/run.py"
python "$suite/token_sort/analyze.py"
```

같은 JAR과 말뭉치를 사용해 다음 두 실험을 이어서 실행한다. ONNX 실험은 두 조건 모두 같은 계측 JAR을 쓰고 세션 생성 시 4개 조건에서만 `setIntraOpNumThreads(4)`를 호출한다. 진단은 Java·Spring AI 바이트코드에 호출 타이머를 추가하고 ONNX 세션 생성 전후의 네이티브 스레드, CPU와 DB 카운터를 읽는다. 진단 시간은 위의 본측정 평균과 별도로 집계한다.

```sh
python "$suite/intra_op/prepare.py"
python "$suite/intra_op/run.py"
python "$suite/intra_op/analyze.py"

python "$suite/diagnosis/prepare.py"
python "$suite/diagnosis/measure.py"
python "$suite/diagnosis/summarize.py"
```

기본 출력은 `runs/minilm-tuning/{token-sort,intra-op,diagnosis}/`이다. 전체 실험을 다시 실행할 때는 새 디렉터리 경로를 `MINILM_RUNS`에 지정해 처음부터 같은 값을 사용한다. 소스·JAR이 다른 체크아웃에 있으면 `BUILD_CHECKOUT`, 검증된 원문·모델이 별도 체크아웃에 있으면 `MINILM_DATA_CHECKOUT`을 지정한다. 각 실험은 임의 이름과 임의 로컬 포트로 PostgreSQL 컨테이너를 생성한다. 저장 벡터 대조에 실패해 컨테이너를 남긴 경우 해당 실행의 `pending-comparison.json`에서 그 이름을 확인할 수 있다.

각 실행의 `result.json`과 분석기의 `summary.json`에서 100개 완료 티켓과 11,264개 벡터를 확인할 수 있다. 검증은 청크 키, 텍스트, 정렬된 벡터 체크섬을 비교하며, 벡터 체크섬이 다르면 같은 키의 384개 좌표와 코사인 유사도를 대조한다. 4·8워커 진단의 `stages-4-to-8.csv`는 모델 호출 안에 ONNX 실행이 포함되는 등 일부 행의 측정 범위가 겹친다. [단계별 진단 그림](results/model-diagnosis.png)
