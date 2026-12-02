"""Prepare two insertion orders with identical base vectors from a PaperShelf embedding TSV."""
import argparse
from collections import defaultdict
from itertools import zip_longest
from pathlib import Path


def prepare(source, destination):
    papers = defaultdict(list)
    for line in source.read_text(encoding="utf-8").splitlines():
        if not line or line.startswith("#"):
            continue
        vector_id, vector = line.split("\t", maxsplit=1)
        paper, _, _ = vector_id.rsplit(":", maxsplit=2)
        if not paper or not vector.strip():
            raise ValueError(f"Incomplete vector row: {vector_id}")
        papers[paper].append(line)

    # Preserve coverage of every paper in the common base; keep the other half for insertion.
    base = [row for rows in papers.values() for row in rows[::2]]
    pending = [rows[1::2] for rows in papers.values()]
    if not any(pending):
        raise ValueError("Need at least two chunks from one paper")
    destination.mkdir(parents=True, exist_ok=False)
    for name, ordered in (
        ("paper", (row for rows in pending for row in rows)),
        ("interleaved", (row for group in zip_longest(*pending) for row in group if row is not None)),
    ):
        with (destination / f"{name}.tsv").open("w", encoding="utf-8") as stream:
            for rows in (base, ordered):
                for row in rows:
                    print(row, file=stream)
    print(len(base))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("new_directory", type=Path)
    args = parser.parse_args()
    prepare(args.source, args.new_directory)
