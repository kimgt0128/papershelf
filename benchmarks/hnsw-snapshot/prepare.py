#!/usr/bin/env python3
"""Compile pristine and patched copies of one pinned upstream source file."""
import argparse
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import urllib.request
from zipfile import ZipFile

HERE = Path(__file__).resolve().parent
MAVEN = 'https://repo.maven.apache.org/maven2/'
JARS = {
    'com/github/jelmerk/hnswlib-core/1.2.1/hnswlib-core-1.2.1.jar':
        '51d2bf016168dfc48cb07b5c0ba8d639481455c88803510c2b74aa0864d148ed',
    'com/github/jelmerk/hnswlib-core/1.2.1/hnswlib-core-1.2.1-sources.jar':
        'ceced27424ee5e1513f680a44b57498832a0b3551a831606c619c204a3eba5e6',
    'org/eclipse/collections/eclipse-collections/9.2.0/eclipse-collections-9.2.0.jar':
        'e9a6e0c786435142274cd319c285b634e8b7492e2ad0ef2ea30802f440d8dbb7',
    'org/eclipse/collections/eclipse-collections-api/9.2.0/eclipse-collections-api-9.2.0.jar':
        '51b8d355c6a158286af8e326709cacebea881f51670cb9be99495ab4715dfac3',
}

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('build_dir', type=Path, help='new directory')
parser.add_argument('--local-jars', type=Path, help='use four Maven-named jars from this directory')
args = parser.parse_args()
build = args.build_dir.resolve()
build.mkdir(parents=True, exist_ok=False)
deps = build / 'jars'
deps.mkdir()
for url, digest in JARS.items():
    dest = deps / Path(url).name
    if args.local_jars:
        shutil.copyfile(args.local_jars / dest.name, dest)
    else:
        urllib.request.urlretrieve(MAVEN + url, dest)
    if hashlib.sha256(dest.read_bytes()).hexdigest() != digest:
        raise SystemExit(f'Unexpected SHA-256 for {dest.name}')

classpath = os.pathsep.join(str(p) for p in sorted(deps.glob('*.jar')) if '-sources' not in p.name)
with ZipFile(deps / 'hnswlib-core-1.2.1-sources.jar') as archive:
    source = archive.read('com/github/jelmerk/hnswlib/core/hnsw/HnswIndex.java')
for name in ['upstream', 'snapshot']:
    directory = build / name
    directory.mkdir()
    (directory / 'HnswIndex.java').write_bytes(source)
    if name == 'snapshot':
        subprocess.run(['patch', '-s', '-i', str(HERE / 'search-layer.patch')], cwd=directory, check=True)
    subprocess.run(['javac', '--release', '8', '-g', '-cp', classpath, '-d', str(directory),
                    str(directory / 'HnswIndex.java')], check=True)
driver = build / 'driver'
driver.mkdir()
subprocess.run(['javac', '--release', '21', '-g', '-cp', classpath, '-d', str(driver),
                str(HERE.parent / 'hnsw/java/HnswBenchmark.java')], check=True)
