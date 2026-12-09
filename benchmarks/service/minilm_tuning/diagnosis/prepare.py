"""Build the diagnostic overlay for the application JAR used in the token sort trial."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
from zipfile import ZipFile

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from layout import PACKAGE, BUILD_CHECKOUT as SOURCE, DATA_CHECKOUT as CORPUS_ROOT, TOKEN_OUTPUT, DIAG_OUTPUT as OUT
PROBES = PACKAGE / "diagnosis/probes"
JAR = SOURCE / "build/libs/papershelf-0.0.1-SNAPSHOT.jar"
JDK = Path(os.environ["JAVA_HOME"])
BUILD = OUT / "build"
OVER = BUILD / "overlay"
CLASSES = BUILD / "BOOT-INF/classes"
LIB = BUILD / "BOOT-INF/lib"
CP = f"{OVER}:{CLASSES}:{LIB}/*"
NATIVE = BUILD / "libstage.dylib"


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def change(text, before, after):
    if text.count(before) != 1:
        raise ValueError(before)
    return text.replace(before, after)


def main():
    measured = json.loads((TOKEN_OUTPUT / "settings.json").read_text())
    sha = digest(JAR)
    assert sha == measured["jarSha256"]
    commit = subprocess.check_output(["git", "-C", SOURCE, "rev-parse", "HEAD"], text=True).strip()
    assert commit == measured["commit"]
    OVER.mkdir(parents=True, exist_ok=True)
    with ZipFile(JAR) as jar:
        for name in jar.namelist():
            if name.startswith(("BOOT-INF/classes/", "BOOT-INF/lib/")):
                jar.extract(name, BUILD)
    classes = []
    for cls in ("PassageVectorWriter", "PaperParagraphStore"):
        initial = SOURCE / f"src/main/java/io/github/kimgt0128/papershelf/index/{cls}.java"
        text = initial.read_text()
        if cls == "PaperParagraphStore":
            changes = [("int inserted =", 'bench.StageProbe.paper(id,version,"metadata");\n        int inserted =')]
        else:
            changes = [
                ("var chunks = chunker.split(paragraphs);", 'bench.StageProbe.paper(paper,version,"vectors");\n        bench.StageProbe.start(8);\n        var chunks = chunker.split(paragraphs);\n        bench.StageProbe.end(8);'),
                ("var vectors = embedWindow(window, totals);", "bench.StageProbe.start(0);\n            var vectors = embedWindow(window, totals);\n            bench.StageProbe.end(0);"),
                ("var encoded = model.embed(texts);", "bench.StageProbe.start(1);\n            var encoded = model.embed(texts);\n            bench.StageProbe.end(1);"),
                ("var rows = new ArrayList", "bench.StageProbe.start(5);\n            var rows = new ArrayList"),
                ("long started = System.nanoTime();\n            jdbc.batchUpdate", "bench.StageProbe.end(5);\n            bench.StageProbe.start(6);\n            long started = System.nanoTime();\n            jdbc.batchUpdate"),
                ("writeNanos += System.nanoTime() - started;", "writeNanos += System.nanoTime() - started;\n            bench.StageProbe.end(6);")]
        for old, new in changes:
            text = change(text, old, new)
        target = BUILD / f"{cls}.java"
        target.write_text(text)
        classes.append(target)
    subprocess.run([JDK / "bin/javac", "-parameters", "-cp", CP, "-d", OVER,
                    *PROBES.glob("*.java"), *classes], check=True)
    subprocess.run([JDK / "bin/java", "-cp", f"{LIB}/*:{OVER}", "Patch", OVER], check=True)
    subprocess.run(["clang", "-dynamiclib", "-O2", "-I" + str(JDK / "include"),
                    "-I" + str(JDK / "include/darwin"), PROBES / "threads.c", "-o", NATIVE], check=True)
    subprocess.run(["clang","-O2",PROBES/"rusage.c","-o",BUILD/"rusage"],check=True)
    for cls, fname in (("org.springframework.ai.transformers.TransformersEmbeddingModel","model-bytecode.txt"),
                       ("ai.onnxruntime.OrtSession$SessionOptions","options-bytecode.txt")):
        with (OUT / fname).open("w") as dest:
            subprocess.run([JDK / "bin/javap", "-cp", f"{LIB}/*", "-c", "-p", cls], stdout=dest, check=True)
    (OUT / "provenance.json").write_text(json.dumps({"jarSha256":sha,"sourceCommit":commit,
        "jdkVersion":subprocess.check_output([JDK/"bin/java","--version"], text=True).strip(),"sources":{p.name:digest(p) for p in PROBES.iterdir()},
        "transformersJar":next(LIB.glob("spring-ai-transformers-*.jar")).name,
        "ortJar":next(LIB.glob("onnxruntime-*.jar")).name},indent=2)+"\n")

if __name__=="__main__":
    main()
