"""Build experimental overlays from the saved baseline JAR; leave the application build untouched."""
import argparse
from pathlib import Path
import hashlib
import json
import os
import subprocess
from zipfile import ZipFile

SOURCE = Path(__file__).resolve().parent
ROOT = SOURCE.parents[2]
PACKAGE = Path("io/github/kimgt0128/papershelf")


def replace_once(source, old, new):
    if source.count(old) != 1:
        raise ValueError("Unexpected application source at " + old)
    return source.replace(old, new)


def prepare(jdk, baseline, out):
    build = out / "build"
    build.mkdir(parents=True, exist_ok=False)
    original = baseline / "measured-app.jar"
    expected = json.loads((baseline / "measured/settings.json").read_text())["jarSha256"]
    if hashlib.sha256(original.read_bytes()).hexdigest() != expected:
        raise ValueError("The baseline application JAR checksum has changed")
    with ZipFile(original) as archive:
        for info in archive.infolist():
            if info.filename.startswith(("BOOT-INF/lib/", "BOOT-INF/classes/")):
                archive.extract(info, build)

    base = build / "BOOT-INF"
    helpers = build / "helpers"
    patched_parent = build / "parent"
    patched_child = build / "child"
    base_cp = str(base / "classes") + os.pathsep + str(base / "lib/*")
    helpers.mkdir()
    subprocess.run([jdk / "bin/javac", "-cp", base_cp, "-d", helpers, *sorted(SOURCE.glob("*.java"))], check=True)
    helper_cp = str(helpers) + os.pathsep + base_cp
    subprocess.run([jdk / "bin/java", "-cp", helper_cp, "SessionThreads", patched_child], check=True)
    child_cp = str(patched_child) + os.pathsep + helper_cp

    changes = {
        "index/MiniLmConfiguration.java": (
            'Path dir) {\n        var model = new TransformersEmbeddingModel();',
            'Path dir, @Value("${papershelf.worker-count}") int workers) {\n'
            '        var model = new ProcessFarm(workers, dir);'),
    }
    schedule = (ROOT / "src/main/java" / PACKAGE / "ingest/WorkerScheduling.java").read_text()
    farm = "io.github.kimgt0128.papershelf.index.ProcessFarm.runPoll"
    if "registrar.addTriggerTask(poller, poller);" in schedule:
        changes["ingest/WorkerScheduling.java"] = (
            "registrar.addTriggerTask(poller, poller);",
            f"int slot = i;\n                registrar.addTriggerTask(() -> {farm}(slot, poller), poller);")
    else:
        changes["ingest/WorkerScheduling.java"] = (
            "registrar.addFixedDelayTask(worker::runOnce, pollDelay);",
            f"int slot = i;\n                registrar.addFixedDelayTask(() -> {farm}(slot, worker::runOnce), pollDelay);")
    overrides = []
    for file, (old, new) in changes.items():
        source = ROOT / "src/main/java" / PACKAGE / file
        target = build / "src" / PACKAGE / file
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(replace_once(source.read_text(), old, new))
        overrides.append(target)
    patched_parent.mkdir()
    subprocess.run([jdk / "bin/javac", "-parameters", "-cp", helper_cp, "-d", patched_parent, *overrides], check=True)
    changes = {str(Path("BOOT-INF/classes") / file.relative_to(folder)): file
               for folder in (helpers, patched_parent) for file in folder.rglob("*.class")
               if file.relative_to(folder).parts[0] == "io"}
    jar = build / "benchmark.jar"
    with ZipFile(original) as source, ZipFile(jar, "w") as result:
        for info in source.infolist():
            file = changes.pop(info.filename, None)
            result.writestr(info, file.read_bytes() if file else source.read(info))
        for name, file in changes.items():
            result.write(file, name)
    meta = dict(baselineSha256=expected, jar=str(jar), childClasspath=child_cp,
                runtime="macOS host JVMs, one MiniLM child per logical poller, local binary pipes",
                onnxIntraOpThreads=2, osCpuQuota=None, coreAffinity=None, childHeap="-Xms64m -Xmx512m")
    (out / "process-settings.json").write_text(json.dumps(meta, indent=2) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("jdk", "baseline", "out"):
        parser.add_argument("--" + name, type=lambda value: Path(value).resolve(), required=True)
    args = parser.parse_args()
    prepare(args.jdk, args.baseline, args.out)
