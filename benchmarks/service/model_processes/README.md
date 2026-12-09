# 워커별 MiniLM 자식 JVM 실험

워커마다 별도 JVM과 MiniLM 세션 한 개를 시작하고 로컬 파이프로 텍스트 배치와 임베딩 결과를 주고받는다. 각 자식 JVM의 ONNX intra-op 설정은 2개이고 OS CPU 할당량과 코어 고정은 사용하지 않는다. 이 코드는 실험용 JAR에만 넣는다.

[300편 고정 입력과 서비스 JAR](../THREAD_SCALING.md)을 준비한다. 방금 빌드한 JAR과 같은 소스 체크아웃을 사용한다. 실험 전용 컨테이너를 `papershelf-minilm-pids-`로 시작하는 이름과 `papershelf.task=thread-benchmark` 라벨로 생성한다. `127.0.0.1:25434` 포트에는 한 번에 한 실험 DB만 바인딩할 수 있다.

```sh
baseline=runs/thread-scaling-300-20261202
out=runs/minilm-processes-300
python3 benchmarks/service/model_processes/prepare.py --jdk "$JAVA_HOME" --baseline "$baseline" --out "$out"
python3 benchmarks/service/model_processes/run.py --jdk "$JAVA_HOME" --baseline "$baseline" --out "$out" --container papershelf-minilm-pids-300
```

기존 300편 실험에서 4워커는 329,148ms, 8워커는 300,737ms였다. 각 조건에서 한 번 측정했다. 두 실행에서 같은 32,881개의 벡터 체크섬을 확인했다. HTTP 서비스의 부모 JVM CPU 사용률과 자식 JVM을 포함한 CPU 소비는 측정 범위가 다르다. [측정 요약](results.json)
