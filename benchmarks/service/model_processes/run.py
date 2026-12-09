"""Run the same 300-paper harness with the prepared application and a fresh experiment DB."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("jdk", "baseline", "out"):
        parser.add_argument("--" + name, type=lambda value: Path(value).resolve(), required=True)
    parser.add_argument("--container", required=True)
    args = parser.parse_args()
    if not args.container.startswith("papershelf-minilm-pids-"):
        parser.error("Supply a separate model-process experiment container")
    settings = json.loads((args.out / "process-settings.json").read_text())
    environment = dict(os.environ, PAPERSHELF_BENCH_JAR=settings["jar"],
                       MINILM_BENCH_CHILD_CLASSPATH=settings["childClasspath"],
                       PAPERSHELF_BENCH_CONTAINER=args.container)
    driver = Path(__file__).resolve().parents[1] / "thread_scaling.py"
    subprocess.run([sys.executable, "-B", driver, "--java-home", args.jdk, "--corpus", args.baseline / "corpus-300",
                    "--shards-root", args.baseline / "shards", "--out", args.out / "measured",
                    "--workers", "4,8", "--repeats", "1"], env=environment, check=True)
