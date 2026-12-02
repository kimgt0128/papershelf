"""Download the versioned, full-text arXiv HTML files in a PaperShelf shard manifest."""

import argparse
import csv
import hashlib
from html.parser import HTMLParser
from io import StringIO
from pathlib import Path
import re
import sys
import tempfile
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


PAPER_ID = re.compile(r"[0-9]{4}\.[0-9]{4,5}v[1-9][0-9]{0,5}")
FIELDS = ("paper_id", "title", "source_url", "html_bytes", "sha256")


class Article(HTMLParser):
    def __init__(self):
        super().__init__()
        self.in_title = False
        self.title_parts = []
        self.in_heading = False
        self.heading_parts = []
        self.cover_parts = []
        self.in_cover = False
        self.in_article = False
        self.paragraphs = 0

    def handle_starttag(self, tag, attrs):
        if tag == "title":
            self.in_title = True
        elif tag == "article":
            self.in_article = True
        elif tag == "h1" and self.in_article:
            self.in_heading = "ltx_title_document" in dict(attrs).get("class", "").split()
        elif tag == "br" and self.in_heading:
            self.heading_parts.append(" ")
        elif tag == "p" and self.in_article:
            self.paragraphs += 1
            self.in_cover = self.paragraphs == 1

    def handle_endtag(self, tag):
        if tag == "title":
            self.in_title = False
        elif tag == "article":
            self.in_article = False
        elif tag == "h1":
            self.in_heading = False
        elif tag == "p":
            self.in_cover = False

    def handle_data(self, data):
        if self.in_title:
            self.title_parts.append(data)
        elif self.in_heading:
            self.heading_parts.append(data)
        elif self.in_cover:
            self.cover_parts.append(data)


def describe(key, data):
    article = Article()
    article.feed(data.decode("utf-8"))
    article.close()
    title = " ".join("".join(article.title_parts).split())
    heading = " ".join("".join(article.heading_parts).split())
    # Headings preserve line-break spacing but can append footnotes to the title.
    if heading and heading.replace(" ", "") == title.replace(" ", ""):
        title = heading
    # Some book-style arXiv HTML names the browser tab after the contents page.
    if title.casefold() == "table of contents":
        title = " ".join("".join(article.cover_parts).split())
    if not title or not article.paragraphs:
        raise ValueError(f"{key}: response contains no full-text article paragraphs")
    return dict(paper_id=key, title=title, source_url=f"https://arxiv.org/html/{key}",
                html_bytes=len(data), sha256=hashlib.sha256(data).hexdigest())


def atomic_write(path, data):
    temp = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    name = Path(temp.name)
    try:
        with temp:
            temp.write(data)
        name.replace(path)
    finally:
        name.unlink(missing_ok=True)


def fetch(shard, reuse_shard=None):
    ids = (shard / "manifest.txt").read_text().splitlines()
    ids = [line.strip() for line in ids if line.strip()]
    if not ids or len(ids) != len(set(ids)) or any(not PAPER_ID.fullmatch(i) for i in ids):
        raise ValueError("manifest.txt must contain unique, versioned arXiv IDs")
    inventory = shard / "inventory.csv"
    expected = {}
    if inventory.exists():
        with inventory.open(encoding="utf-8", newline="") as source:
            expected = {row["paper_id"]: row["sha256"] for row in csv.DictReader(source)}
    rows = []
    previous_request = 0.0
    for key in ids:
        path = shard / f"{key}.html"
        reusable = reuse_shard / path.name if reuse_shard else None
        cached = path.exists()
        if cached:
            data = path.read_bytes()
        elif reusable and reusable.is_file():
            data = reusable.read_bytes()
        else:
            # One connection at a time, spaced even when the preceding transfer was fast.
            time.sleep(max(0, 3.1 - (time.monotonic() - previous_request)))
            previous_request = time.monotonic()
            request = Request(f"https://arxiv.org/html/{key}",
                              headers={"User-Agent": "PaperShelf research corpus/1.0"})
            try:
                with urlopen(request, timeout=60) as response:
                    data = response.read()
            except (HTTPError, URLError, TimeoutError) as e:
                raise RuntimeError(f"{key}: {e}; rerun to resume") from e
        row = describe(key, data)
        if key in expected and row["sha256"] != expected[key]:
            raise ValueError(f"{key}: HTML bytes differ from inventory.csv (sha256)")
        if not cached:
            atomic_write(path, data)
        rows.append(row)
        print(f"{key}\t{row['html_bytes']} bytes\t{row['title']}", flush=True)
    buffer = StringIO(newline="")
    writer = csv.DictWriter(buffer, fieldnames=FIELDS, lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    encoded = buffer.getvalue().encode()
    if not inventory.exists() or inventory.read_bytes() != encoded:
        atomic_write(inventory, encoded)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("shard", type=Path, help="directory containing manifest.txt")
    parser.add_argument("--reuse-shard", type=Path, help="copy matching HTML files from this local shard")
    args = parser.parse_args()
    try:
        fetch(args.shard, args.reuse_shard)
    except (OSError, RuntimeError, ValueError) as error:
        sys.exit(str(error))
