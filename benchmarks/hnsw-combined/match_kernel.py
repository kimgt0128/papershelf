"""Keep the kernel's exact base/update rows and append 64 queries from disjoint papers."""
import argparse
from pathlib import Path
from random import Random
import shutil


def paper_id(line):
    vector_id = line.split("\t", 1)[0]
    paper, _, _ = vector_id.rsplit(":", 2)
    return paper


def prepare(kernel_order, query_pool, output):
    with kernel_order.open() as stream:
        indexed_papers = {paper_id(line) for line in stream}
    with query_pool.open() as stream:
        candidates = [line for line in stream if paper_id(line) not in indexed_papers]
    queries = Random(8401).sample(candidates, 64)
    with kernel_order.open() as source, output.open("x") as destination:
        shutil.copyfileobj(source, destination)
        destination.writelines(queries)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kernel_order", type=Path, help="paper.tsv or interleaved.tsv from graph/paper_orders.py")
    parser.add_argument("query_pool", type=Path, help="larger corpus with papers not present in kernel_order")
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    prepare(args.kernel_order, args.query_pool, args.output)
