"""Add one session-construction hook to a benchmark-only copy of the verified service JAR."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
from zipfile import ZipFile

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from layout import PACKAGE, BUILD_CHECKOUT as SOURCE, TOKEN_OUTPUT, INTRA_OUTPUT as OUT
PROBES = PACKAGE / "diagnosis/probes"
ORIGINAL = SOURCE / "build/libs/papershelf-0.0.1-SNAPSHOT.jar"
BUILD = OUT / "build"
JDK = Path(os.environ["JAVA_HOME"])

def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()

def main():
    prior = json.loads((TOKEN_OUTPUT / "settings.json").read_text())
    assert digest(ORIGINAL) == prior["jarSha256"]
    assert subprocess.check_output(["git","-C",SOURCE,"rev-parse","HEAD"], text=True).strip() == prior["commit"]
    overlay = BUILD / "BOOT-INF/classes"
    overlay.mkdir(parents=True,exist_ok=True)
    lib = BUILD / "deps"
    lib.mkdir(exist_ok=True)
    with ZipFile(ORIGINAL) as jar:
        for name in jar.namelist():
            if name.startswith(("BOOT-INF/lib/spring-ai-transformers-", "BOOT-INF/lib/onnxruntime-",
                                "BOOT-INF/lib/spring-core-")) and name.endswith(".jar"):
                (lib / Path(name).name).write_bytes(jar.read(name))
    subprocess.run([JDK/"bin/javac","-cp",f"{lib}/*","-d",BUILD,PACKAGE/"intra_op/PatchAdapter.java"],check=True)
    subprocess.run([JDK/"bin/javac","-cp",f"{lib}/*","-d",overlay,PACKAGE/"intra_op/StageProbe.java"],check=True)
    subprocess.run([JDK/"bin/java","-cp",f"{BUILD}:{lib}/*","PatchAdapter",overlay],check=True)
    subprocess.run(["clang","-dynamiclib","-O2","-I"+str(JDK/"include"),"-I"+str(JDK/"include/darwin"),
                    PROBES/"threads.c","-o",BUILD/"threads.dylib"],check=True)
    subprocess.run(["clang","-O2",PROBES/"rusage.c","-o",BUILD/"rusage"],check=True)
    target = BUILD / "service.jar"
    shutil.copyfile(ORIGINAL,target)
    with ZipFile(target, "a") as jar:
        for source in sorted(overlay.rglob("*.class")):
            path = source.relative_to(BUILD).as_posix()
            assert path not in jar.namelist()
            jar.write(source, path)
    (OUT/"provenance.json").write_text(json.dumps(dict(originalJarSha256=digest(ORIGINAL),
        benchmarkJarSha256=digest(target),sourceCommit=prior["commit"],jdkVersion=subprocess.check_output([JDK/"bin/java","--version"], text=True).strip(),
        libraries=sorted(s.name for s in lib.glob("*.jar")),patchedBeforeWarmup=True,
        sources={p.name:digest(p) for p in (PACKAGE/"intra_op/prepare.py",PACKAGE/"intra_op/StageProbe.java",PACKAGE/"intra_op/PatchAdapter.java",
                    PROBES/"threads.c",PROBES/"rusage.c")}),indent=2)+"\n")

if __name__ == "__main__":
    main()
