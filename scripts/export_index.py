#!/usr/bin/env python3
"""Export a PaperShelf search index as guarded SQL using psql and its PG* connection settings."""
import argparse
import gzip
import os
from pathlib import Path
import shutil
import subprocess
import tempfile


TABLES = {
    "paper_versions": ("paper_id version html_sha256", "paper_id, version"),
    "paper_paragraphs": ("paper_id version paragraph_id section text source_uri", "paper_id, version, paragraph_id"),
    "passages": ("paper_id version paragraph_id start_offset text embedding", "paper_id, version, paragraph_id, start_offset"),
}

RESTORE_START = """BEGIN;
SET LOCAL client_encoding = 'UTF8';
SET LOCAL standard_conforming_strings = on;
SET LOCAL search_path = pg_catalog, public;
LOCK TABLE public.paper_versions, public.paper_paragraphs, public.passages,
           public.passage_index_profile IN SHARE ROW EXCLUSIVE MODE;"""

RESTORE_GUARD = """DO $guard$
BEGIN
    IF EXISTS (SELECT FROM public.paper_versions) OR EXISTS (SELECT FROM public.paper_paragraphs)
       OR EXISTS (SELECT FROM public.passages) THEN
        RAISE EXCEPTION 'Restore requires empty paper_versions, paper_paragraphs and passages';
    END IF;
    IF (SELECT profile FROM public.passage_index_profile WHERE singleton) IS DISTINCT FROM
       current_setting('papershelf.snapshot_profile') THEN
        RAISE EXCEPTION 'Initialize the destination with the identical embedding and chunk profile';
    END IF;
END;
$guard$;"""


def export_sql(expected):
    check = ""
    if expected is not None:
        check = f"""
        IF (SELECT count(*) FROM public.paper_versions) <> {expected} THEN
            RAISE EXCEPTION 'Expected {expected} paper versions in the source';
        END IF;"""
    # All reads share one snapshot. Only SELECT results go to the restore script.
    statements = [f"""
        BEGIN TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY;
        SET LOCAL search_path = pg_catalog, public;
        SET LOCAL extra_float_digits = 3;
        DO $preflight$ BEGIN
            IF NOT EXISTS (SELECT FROM public.passage_index_profile WHERE singleton) THEN
                RAISE EXCEPTION 'Source has no embedding and chunk profile';
            END IF;
            IF EXISTS (SELECT FROM public.paper_versions v WHERE NOT EXISTS
                (SELECT FROM public.passages p WHERE p.paper_id = v.paper_id AND p.version = v.version)) THEN
                RAISE EXCEPTION 'At least one source paper version is not indexed';
            END IF;{check}
        END; $preflight$;
    """, "SELECT $script$" + RESTORE_START + "$script$;", """
        SELECT format('SET LOCAL papershelf.snapshot_profile = %L;', profile)
        FROM public.passage_index_profile WHERE singleton;
    """, "SELECT $script$" + RESTORE_GUARD + "$script$;"]
    counts = ", ".join(f"(SELECT count(*) FROM public.{table}) AS {table}" for table in TABLES)
    statements.append(f"SELECT {counts} \\gset")
    for table, (fields, order) in TABLES.items():
        columns = ", ".join(fields.split())
        literals = ", ".join(["%L"] * len(fields.split()))
        # PostgreSQL quotes values. Group the statements to limit protocol round trips.
        statements.append(f"""
            SELECT (CASE WHEN (n - 1) % 128 = 0 THEN 'INSERT INTO public.{table} ({columns}) VALUES ' ELSE '' END) ||
                   format('({literals})', {columns}) ||
                   (CASE WHEN n % 128 = 0 OR n = :{table} THEN ';' ELSE ',' END)
            FROM (SELECT {columns}, row_number() OVER (ORDER BY {order}) AS n FROM public.{table}) AS ordered
            ORDER BY {order};
        """)
    equal_counts = " AND ".join(f"(SELECT count(*) FROM public.{table}) = %s" for table in TABLES)
    counts_args = ", ".join(f":{table}" for table in TABLES)
    statements.append(f"""
        SELECT format($script$DO $guard$ BEGIN IF NOT ({equal_counts}) THEN
            RAISE EXCEPTION 'Restored row count mismatch'; END IF; END; $guard$;$script$, {counts_args});
        SELECT 'COMMIT;';
        COMMIT;
    """)
    return "\n".join(statements)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="New .sql.gz file")
    parser.add_argument("--expect-papers", type=int, help="Abort if the snapshot's version count differs")
    parser.add_argument("--psql", default="psql", help="Path to the PostgreSQL client")
    args = parser.parse_args()
    if args.output.exists() or (args.expect_papers is not None and args.expect_papers < 0):
        parser.error("use a new output path and a nonnegative expected count")
    with tempfile.TemporaryFile(mode="w+b") as commands:
        commands.write(export_sql(args.expect_papers).encode())
        commands.seek(0)
        with tempfile.NamedTemporaryFile(dir=args.output.parent, suffix=".partial", delete=False) as dest:
            temp = Path(dest.name)
        try:
            env = {**os.environ, "PGCLIENTENCODING": "UTF8"}
            cmd = [args.psql, "-XqAt", "-v", "ON_ERROR_STOP=1", "-v", "FETCH_COUNT=256"]
            with temp.open("wb") as raw, gzip.GzipFile(filename="", fileobj=raw, mode="wb", mtime=0) as zipped:
                with subprocess.Popen(cmd, stdin=commands, stdout=subprocess.PIPE, env=env) as process:
                    try:
                        shutil.copyfileobj(process.stdout, zipped, 256 * 1024)
                    finally:
                        process.stdout.close()
                    if process.wait():
                        raise SystemExit("Index export failed in psql")
            os.link(temp, args.output)
        finally:
            temp.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
