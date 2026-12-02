# 적재 중 JVM 메모리와 GC 측정

macOS 또는 Linux에서 서비스와 같은 사용자로 JDK 21을 실행한다. 아래처럼 서버 Java 프로세스를 직접 시작하면 셸의 `$!`가 측정할 PID다. 이미 `bootRun`으로 시작했다면 `"$JAVA_HOME/bin/jcmd" -l`에서 PaperShelf 애플리케이션 행의 PID를 찾는다. Gradle 데몬에는 별도의 PID가 있다.

```sh
./gradlew bootJar
"$JAVA_HOME/bin/java" -jar build/libs/papershelf-0.0.1-SNAPSHOT.jar \
  --papershelf.worker-count=4 --papershelf.poll-ms=100 > runs-service.log 2>&1 &
service_pid=$!
```

DB와 모델, 원문 준비는 [로컬 실행](../README.md#로컬-실행)을 따른다. 서버 상태가 `UP`이면 같은 터미널에서 접수한다. `--base`와 PID는 같은 서비스 인스턴스를 지정한다. Docker 컨테이너 안에 JVM이 있는 경우 측정기도 같은 PID 네임스페이스에서 실행한다.

```sh
python3 scripts/bench_ingest.py --base http://127.0.0.1:8080 --corpus-root corpus \
  --shard ticket-100 --out runs/ingest.json --jvm-pid "$service_pid"
python3 scripts/plot_jvm_memory.py runs/ingest.jvm.csv --out runs/ingest-memory.png
```

Python 표준 라이브러리와 JDK의 로컬 Attach/JMX를 사용한다. PNG를 그릴 때는 matplotlib가 필요하다. attach가 비활성화되었거나 같은 사용자로 접근할 수 없으면 접수 전에 종료한다. JDK가 연결할 때 대상 JVM의 로컬 관리 에이전트를 초기화할 수 있다. 원격 JMX 포트를 열 필요는 없다.

## 출력 읽기

`ingest.json`의 `elapsedSeconds`는 첫 적재 요청 직전부터 전체 작업의 마지막 응답을 관측할 때까지다. `jvmMetrics`에 요약을 쓰고 `ingest.jvm.csv`에 관측 시각(Unix ms)과 원래 값을 남긴다. 출력에는 새 파일명을 사용한다.

| 지표 | 단위와 의미 |
| --- | --- |
| `memory.heap_used_bytes` | GC가 관리하는 힙에서 사용 중인 바이트. `start`, `sampledPeak`, `end`를 비교한다. |
| `memory.heap_committed_bytes`, `memory.heap_max_bytes` | JVM이 힙에 확보한 바이트와 힙 상한. |
| `memory.nonheap_used_bytes`, `memory.nonheap_committed_bytes` | 메타스페이스, 코드 캐시 등 JVM 비힙 영역의 사용량과 확보량. |
| `memory.rss_bytes` | OS가 보고하는 서버 프로세스의 상주 메모리. macOS의 `ps rss` 및 Linux의 `/proc/PID/status` 값을 바이트로 변환한다. Java 힙, 비힙, 스레드 스택, 네이티브 ONNX 메모리, 공유 매핑 등이 함께 반영된다. RSS와 힙의 차이만으로 ONNX 할당량을 계산할 수 없다. |
| `gc[수집기 이름].countDelta`, `collectionMsDelta` | 각 `GarbageCollectorMXBean`의 시작·종료 누적값 차이. JVM이 보고한 수집 횟수와 누적 수집 시간(ms)이다. 애플리케이션 정지 시간이나 GC CPU 시간을 별도로 측정하려면 GC 로그나 JFR가 필요하다. |

측정기 연결 후 기준값을 읽고, 작업 중 약 1초마다, 마지막 응답 직후 한 번 더 읽는다. 연결·소스 컴파일·종료 표본을 기다리는 시간은 `elapsedSeconds`에서 제외한다. 표본 수집 자체에는 비용이 있으므로 A/B 비교에서는 두 실행 모두 같은 옵션을 사용한다. `sampledPeak`는 수집한 값 중 최댓값이다. 짧은 순간의 정점은 표본 사이에서 지나갈 수 있다.

GC 값이 지원되지 않거나 양 끝 표본을 얻지 못하면 차이를 `null`로 기록한다. 연결이 중간에 끊기면 요약의 `status`는 `partial`이고, 이후 표본의 `error`와 빈 수치 열을 확인할 수 있다. 최댓값은 성공한 표본들로 계산한다. RSS 조회 실패도 `rss_error` 열에 남긴다. JVM이 재시작되면 새 프로세스로 재연결하지 않는다.

여러 조건을 직접 반복하는 Python 드라이버에서도 `scripts` 경로에서 `from jvm_metrics import JvmMetrics`로 가져와 같은 형식을 쓸 수 있다. 조건마다 새 경로와 실제 서버 PID를 넘기고, HTTP 적재 타이머는 `with` 블록 안에서 시작하고 종료한다.

```python
with JvmMetrics(service_process.pid, trial_dir / "ingest.jvm.csv") as metrics:
    start = time.monotonic()
    jobs = track_ingest(options, start)
    elapsed = time.monotonic() - start
result = {"elapsedSeconds": elapsed, "jobs": jobs, "jvmMetrics": metrics.summary()}
```
