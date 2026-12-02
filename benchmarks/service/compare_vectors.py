"""Compare source identities and cosine similarity of two sorted pgvector COPY exports."""
import argparse
from itertools import zip_longest
import json
import math
from pathlib import Path


def compare(left, right):
    rows = 0
    minimum_cosine = 1.0
    maximum_delta = 0.0
    with left.open() as a, right.open() as b:
        for line_a, line_b in zip_longest(a, b):
            if line_a is None or line_b is None:
                raise ValueError("Different numbers of indexed rows")
            key_a, vector_a = line_a.rstrip("\n").rsplit("\t", 1)
            key_b, vector_b = line_b.rstrip("\n").rsplit("\t", 1)
            if key_a != key_b:
                raise ValueError(f"Different source keys at row {rows + 1}")
            va, vb = json.loads(vector_a), json.loads(vector_b)
            if len(va) != len(vb) or not va or not all(map(math.isfinite, va + vb)):
                raise ValueError(f"Invalid vectors at {key_a}")
            norm_product = math.sqrt(sum(x*x for x in va) * sum(y*y for y in vb))
            cosine = sum(x*y for x, y in zip(va, vb)) / norm_product
            minimum_cosine = min(minimum_cosine, cosine)
            maximum_delta = max(maximum_delta, max(abs(x-y) for x, y in zip(va, vb)))
            rows += 1
    if rows == 0:
        raise ValueError("Empty vector export")
    return {"sameSourceKeys": rows, "minCosineSimilarity": minimum_cosine, "maxCoordinateDelta": maximum_delta}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("candidate", type=Path)
    args = parser.parse_args()
    print(json.dumps(compare(args.baseline, args.candidate), indent=2))
