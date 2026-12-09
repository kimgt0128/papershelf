"""Build paired PostgreSQL images from one verified pgvector checkout and toolchain."""
import argparse
from pathlib import Path
import shutil
import subprocess
import tempfile

HERE = Path(__file__).resolve().parent
COMMIT = "f37c13f68b57d2c3472b2214fbcff699d6d34876"
TAG = "v0.8.7"
IMAGE = "papershelf/pgvector-page-snapshot:0.8.7"
VARIANTS = ("upstream", "snapshot", "upstream-diag", "snapshot-diag")


def instrument(source):
    file = source / "src/hnswutils.c"
    text = file.read_text()
    # The unmodified arm needs the same candidate predicate for comparable counters.
    if "bool newNeighbor)" not in text:
        for before, after in (
            ("double *maxDistance, HnswElement * element)\n", "double *maxDistance, HnswElement * element, bool newNeighbor)\n"),
            ("loadVec, maxDistance, &element);", "loadVec, maxDistance, &element, false);"),
            ("&f->distance, &eElement);", "&f->distance, &eElement, inserting && skipElement == NULL);"),
        ):
            assert text.count(before) == 1
            text = text.replace(before, after)
    start = text.index("static void\nHnswLoadElementImpl(")
    end = text.index("\n}\n", start)
    body = text[start:end]
    assert body.count("LockBuffer(buf, BUFFER_LOCK_SHARE);") == 1
    assert body.count("UnlockReleaseBuffer(buf);") in (1, 2)
    body = body.replace("Buffer\t\tbuf;", "Buffer\t\tbuf;\n\tPageProfileSample sample;")
    body = body.replace("LockBuffer(buf, BUFFER_LOCK_SHARE);",
                        "PageProfileLock(buf, &sample, newNeighbor && DatumGetPointer(q->value) != NULL);")
    body = body.replace("UnlockReleaseBuffer(buf);", "PageProfileUnlock(buf, &sample);")
    file.write_text(text[:start] + '#include "page_profile.h"\n\n' + body + text[end:])
    shutil.copyfile(HERE / "page_profile.h", source / "src/page_profile.h")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, help="existing git clone containing v0.8.7")
    parser.add_argument("--skip-toolchain", action="store_true", help="reuse the local benchmark compiler image")
    parser.add_argument("variants", nargs="*", metavar="VARIANT", help=", ".join(VARIANTS))
    args = parser.parse_args()
    chosen = args.variants or VARIANTS
    if set(chosen) - set(VARIANTS):
        parser.error("unknown variant")
    with tempfile.TemporaryDirectory(prefix="pgvector-build-") as tmp:
        work = Path(tmp)
        if args.source:
            upstream = args.source.resolve()
        else:
            upstream = work / "upstream"
            subprocess.run(["git", "clone", "--quiet", "--depth", "1", "--branch", TAG,
                            "https://github.com/pgvector/pgvector.git", upstream], check=True)
        oid = subprocess.check_output(["git", "-C", upstream, "rev-parse", TAG+"^{commit}"], text=True).strip()
        if oid != COMMIT:
            raise ValueError(f"unexpected {TAG} commit {oid}")
        archive = work / "upstream.tar"
        subprocess.run(["git", "-C", upstream, "archive", COMMIT, "-o", archive], check=True)
        if not args.skip_toolchain:
            subprocess.run(["docker", "build", "-t", IMAGE+"-toolchain", "-f", HERE/"Dockerfile.toolchain", HERE], check=True)
        for variant in chosen:
            context = work / variant
            source = context / "source"
            source.mkdir(parents=True)
            subprocess.run(["tar", "-xf", archive, "-C", source], check=True)
            if variant.startswith("snapshot"):
                with (HERE / "snapshot.patch").open("rb") as patch:
                    subprocess.run(["patch", "-p1"], stdin=patch, cwd=source, check=True)
            if variant.endswith("-diag"):
                instrument(source)
            tag = IMAGE+"-"+variant
            subprocess.run(["docker", "build", "--provenance=false", "--build-arg", "VARIANT="+variant,
                            "-f", HERE/"Dockerfile", "-t", tag, context], check=True)
            print(tag, subprocess.check_output(["docker", "run", "--rm", "--network", "none", "--entrypoint",
                  "sha256sum", tag, "/usr/lib/postgresql/17/lib/vector.so"], text=True).strip(), flush=True)


if __name__ == "__main__":
    main()
