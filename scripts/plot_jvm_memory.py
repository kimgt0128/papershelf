"""Plot the sampled heap, non-heap and resident memory of a local ingestion JVM."""
import argparse
import csv
from pathlib import Path


SERIES = {
    "heap_used_bytes": ("Used heap", "#2868ac"),
    "nonheap_used_bytes": ("Used non-heap", "#568476"),
    "rss_bytes": ("Process RSS", "#444b55"),
}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("samples", type=Path, help="CSV written by bench_ingest.py --jvm-pid")
    parser.add_argument("--out", required=True, type=Path, help="destination PNG")
    args = parser.parse_args()
    if args.out.suffix.lower() != ".png":
        parser.error("--out must be a PNG file")
    with args.samples.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        required = {"sample_time_unix_ms", *SERIES}
        if not required.issubset(reader.fieldnames or []):
            parser.error("input CSV is missing a time or memory column")
        rows = [row for row in reader if row["sample_time_unix_ms"]]
    if not any(row[key] for row in rows for key in SERIES):
        parser.error("no memory measurements in this CSV")

    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError:
        parser.error("plotting requires matplotlib")

    start = int(rows[0]["sample_time_unix_ms"])
    seconds = [(int(row["sample_time_unix_ms"]) - start) / 1000 for row in rows]
    fig, ax = plt.subplots(figsize=(8.5, 4), layout="constrained")
    for key, (label, color) in SERIES.items():
        if any(row[key] for row in rows):
            values = [int(row[key]) / (1024 ** 2) if row[key] else float("nan") for row in rows]
            ax.plot(seconds, values, color=color, label=label, linewidth=2,
                    marker="o" if len(rows) < 10 else None, markersize=4)
    ax.set(xlabel="Time since first sample (s)", ylabel="Memory (MiB)", ylim=(0, None))
    ax.set_title("JVM memory during ingestion", loc="left")
    ax.spines[["top", "right"]].set_visible(False)
    ax.grid(axis="y", color="#e4e7eb")
    ax.legend(frameon=False)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(args.out, dpi=160, facecolor="white")
    plt.close(fig)


if __name__ == "__main__":
    main()
