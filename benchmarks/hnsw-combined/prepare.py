#!/usr/bin/env python3
"""Build four matched jelmerk HNSW implementations from the same verified source artifact."""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("build_dir", type=Path, help="new directory for all compiled implementations")
    parser.add_argument("--local-jars", type=Path, help="use already downloaded pinned Maven artifacts")
    args = parser.parse_args()
    here = Path(__file__).resolve().parent
    build = args.build_dir.resolve()
    original = [sys.executable, str(here.parent / "hnsw-snapshot" / "prepare.py"), str(build)]
    if args.local_jars:
        original.extend(["--local-jars", str(args.local_jars.resolve())])
    subprocess.run(original, check=True)

    jars = sorted(p for p in (build / "jars").glob("*.jar") if "-sources" not in p.name)
    classpath = os.pathsep.join(map(str, jars))
    for base, name in (("upstream", "grouped"), ("snapshot", "combined")):
        directory = build / name
        directory.mkdir()
        source = directory / "HnswIndex.java"
        shutil.copyfile(build / base / source.name, source)
        subprocess.run(["patch", "-s", "-i", str(here / "group-backlinks.patch")], cwd=directory, check=True)
        subprocess.run(["javac", "--release", "8", "-g", "-cp", classpath, "-d", str(directory), str(source)],
                       check=True)


if __name__ == "__main__":
    main()
