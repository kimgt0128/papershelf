"""Split one downloaded PaperShelf corpus into deterministic round-robin ingestion jobs."""
import argparse
from pathlib import Path
import re
import tempfile


def split(source, target, count):
    source = source.resolve(strict=True)
    target = target.absolute()
    ids = list(dict.fromkeys(key.strip() for key in (source / "manifest.txt").read_text().splitlines() if key.strip()))
    if not 1 <= count <= len(ids):
        raise ValueError("Choose between one shard and the number of unique papers")
    if target.exists():
        raise FileExistsError(target)
    for key in ids:
        if not re.fullmatch(r"[0-9]{4}\.[0-9]{4,5}v[1-9][0-9]{0,5}", key):
            raise ValueError(f"Invalid arXiv version: {key}")
        if not (source / (key + ".html")).is_file():
            raise FileNotFoundError(key + ".html")
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as temp:
        staging = Path(temp) / "corpus"
        staging.mkdir()
        for i in range(count):
            shard = staging / f"pilot-{i+1}"
            shard.mkdir()
            papers = ids[i::count]
            (shard / "manifest.txt").write_text("\n".join(papers) + "\n")
            for key in papers:
                name = key + ".html"
                (shard / name).symlink_to(source / name)
        staging.rename(target)
    print(f"{len(ids)} papers, {count} shards under {target}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("target", type=Path, help="new directory to use as papershelf.corpus-root")
    parser.add_argument("--shards", type=int, required=True)
    args = parser.parse_args()
    split(args.source, args.target, args.shards)
