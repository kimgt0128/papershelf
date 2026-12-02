# Apple Silicon에서 MiniLM 실행 장치 비교

같은 300편에서 글 파싱을 끝낸 뒤 임베딩만 실행하는 조건과 실제 HTTP 적재 요청이 끝날 때까지를 각각 측정한다. 모델, 384차원, 4워커, 길이 정렬 범위 64, 배치 16, 청크 256·오버랩 64, PostgreSQL의 HNSW 인덱스를 고정한다. 단독 처리량은 32,881개 벡터를 네 워커가 모두 끝날 때까지 흐른 시간으로 나눈다.

1. [300편 입력과 JAR](../THREAD_SCALING.md)을 준비한 뒤 [단계 계측](../stage_cpu/README.md)의 `prepare.py`까지 실행한다. Core ML 실험은 이 단계에서 푼 원본 JAR의 클래스와 라이브러리를 읽는다.
2. 전용 컨테이너는 `papershelf-coreml-300-20261203`, 라벨은 `papershelf.task=coreml-300-20261203`, 바인딩은 `127.0.0.1:25438:5432`를 쓴다. 서비스 포트는 28098이다.
3. macOS와 JDK 21에서 다음 명령을 실행한다. 장치 진단에는 Xcode Instruments가 필요하다.

```sh
src=benchmarks/service/apple_coreml
run=runs/coreml-300-20261203
boot=runs/stage-cpu-300-20261203/build/BOOT-INF
mkdir -p "$run/classes" "$run/diagnostic-four"
cp="$run/classes:$boot/classes:$boot/lib/*"
"$JAVA_HOME/bin/javac" -cp "$cp" -d "$run/classes" "$src/"*.java
"$JAVA_HOME/bin/java" -cp "$cp" bench.apple.ProviderPatch "$run/classes"
python3 "$src/measure.py"
clang -fobjc-arc -fblocks -framework Foundation -framework CoreML "$src/Plan.m" -o "$run/diagnostic-four/plan"
python3 "$src/diagnose.py" coreml
python3 "$src/report.py"
```

기존 실행은 첫 회차의 CPU·Core ML 양쪽이 완료됐다. 순서를 뒤집은 두 번째 회차 도중 실험을 중단했다. [완료된 네 실행](results/trials.csv)에서 임베딩 단독은 125.09 → 56.39벡터/초, 전체 적재는 281,294 → 626,344ms였다. [별도 장치 추적](results/device.json)에서 대상 JVM의 GPU Compute 실행은 18.89초 중 121.79ms였다. Core ML 제공자가 맡은 연산 중 CPU에서 실행된 부분도 있어 이 기록은 모델 전체의 GPU 점유율을 뜻하지 않는다.
