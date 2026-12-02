# Java 워커와 ONNX 보조 스레드의 CPU 측정

같은 300편에서 모델 호출, 모델 입력·출력 준비, JDBC INSERT와 실제 커밋에 걸린 시간을 기록한다. 워커 스레드의 CPU 실행 시간과 실행 준비 상태에서 CPU를 기다린 시간은 macOS Instruments의 System Trace로 나누어 본다. 여러 워커가 함께 사용하는 ONNX 보조 스레드의 CPU 시간은 프로세스 전체 구간으로 제시한다.

1. [300편 실험 준비](../THREAD_SCALING.md)에 따라 JAR, 본문, 샤드, 예열 논문과 기본 결과 파일을 준비한다. JDK 21, Xcode Instruments 및 Python 패키지 `lxml`, `matplotlib`, `numpy`를 사용한다.
2. 전용 PostgreSQL 컨테이너 이름은 `papershelf-stage-cpu-300-20261203`, 라벨은 `papershelf.task=thread-benchmark`, 포트는 `127.0.0.1:25435:5432`로 지정한다. 사용자, 암호, DB는 300편 준비 문서와 같다. 서비스 포트는 28093이다.
3. `python3 benchmarks/service/stage_cpu/prepare.py`로 계측 코드를 빌드한다. 첫 번째 터미널에서 `python3 benchmarks/service/stage_cpu/observe.py`를 시작한 뒤, 다른 터미널에서 다음 실행을 시작한다.

```sh
python3 benchmarks/service/stage_cpu/run.py r1-w4 r1-w8 r1-w1 r1-w16 r1-w2 r2-w4 r2-w8 r3-w4 r3-w8
python3 benchmarks/service/stage_cpu/export_trace.py
python3 benchmarks/service/stage_cpu/report.py
python3 benchmarks/service/stage_cpu/milliseconds.py
```

첫 번째 반복은 System Trace와 JFR을 수집한다. 같은 4·8워커에서 추가 두 번은 외부 프로파일러 없이 반복한다. 원자료와 생성된 보고서는 `runs/stage-cpu-300-20261203/`에 저장한다. 당시 실행값은 [워커별 측정표](results/실행별-측정값.csv)와 [4워커 기준 차이](results/요약-4워커대비-ms.csv)에서 확인할 수 있다. 당시 큐는 10편 단위로 작업을 분배했다.
