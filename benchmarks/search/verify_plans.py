"""Check the application's search query on a disposable pgvector DB via psql (PG* environment)."""
import json
from pathlib import Path
import re
import subprocess
import uuid


RESOURCES = Path(__file__).resolve().parents[2] / "src/main/resources"
SEARCH = (RESOURCES / "search/passages.sql").read_text().strip().rstrip(";")
QUERY_VECTOR = "'[" + ",".join(["0.9", "0.1", "0.3", "0.5"] + ["0"] * 380) + "]'"
FIXTURE = """
    INSERT INTO paper_versions
    SELECT '9200.' || lpad(p::text, 4, '0'), version, 'hash'
    FROM generate_series(1,48) p CROSS JOIN generate_series(1,2) version;
    INSERT INTO paper_paragraphs
    SELECT paper_id, version, 1, 'section', 'parent', 'https://example.org' FROM paper_versions;
    INSERT INTO passages (paper_id, version, paragraph_id, start_offset, text, embedding)
    SELECT paper_id, version, 1, i, 'alpha',
        (ARRAY[sin(i*0.73+version), cos(i*1.3+version), cos(i*0.5+p), sin(p*0.2-i)]::real[]
        || array_fill(0::real, ARRAY[380]))::vector
    FROM (SELECT paper_id, version, substring(paper_id,6)::integer AS p FROM paper_versions) papers
    CROSS JOIN generate_series(1,80) i;
"""
CASES = [
    ("exact_global", False, False, 80),
    ("hnsw_global", True, False, 80),
    ("hnsw_pinned", True, True, 1),
    ("hnsw_global_underfill", True, False, 1),
]


def migration(version):
    return next((RESOURCES / "db/migration").glob(f"V{version}__*.sql")).read_text()


def statements():
    schema = "search_verify_" + uuid.uuid4().hex
    yield f"BEGIN; CREATE SCHEMA {schema}; SET LOCAL search_path TO {schema}, public;"
    yield "CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA public;"
    yield "\\echo ##engine"
    yield "SELECT json_build_object('postgres', version(), 'pgvector', extversion) FROM pg_extension WHERE extname='vector';"
    for version in (2, 4, 5):
        yield migration(version)
    yield FIXTURE
    yield migration(6)
    yield "ANALYZE passages; ANALYZE paper_paragraphs; SET LOCAL hnsw.iterative_scan = off;"
    for name, ann, pinned, ef_search in CASES:
        params = {
            "paper": "'9200.0006'" if pinned else "NULL::text", "version": "1" if pinned else "NULL::int",
            "use_hnsw": str(ann), "hybrid": "false", "terms": "'alpha'", "embedding": QUERY_VECTOR,
        }
        query = re.sub(r":(paper|version|use_hnsw|hybrid|terms|embedding)\b", lambda m: params[m[1]], SEARCH)
        yield f"SET LOCAL hnsw.ef_search = {ef_search};"
        yield f"\\echo ##plan_{name}"
        yield f"EXPLAIN (ANALYZE, FORMAT JSON) {query};"
        yield f"\\echo ##rows_{name}"
        # Include keys in exact ranking order so equality checks detect a wrong tie break as well.
        yield f"""
            SELECT json_build_object(
                'versions', array_agg(DISTINCT version), 'papers', array_agg(DISTINCT paper_id),
                'fallback', bool_or(exact_fallback), 'keys', array_agg(
                    concat_ws('/', paper_id, version, paragraph_id, start_offset)
                    ORDER BY score DESC, paper_id, paragraph_id, start_offset))
            FROM ({query}) rows;
        """
    yield "ROLLBACK;"


def used_indexes(node):
    if node.get("Index Name") and node["Actual Loops"]:
        yield node["Index Name"]
    for child in node.get("Plans", []):
        yield from used_indexes(child)


def main():
    output = subprocess.run(["psql", "-XqAt", "-v", "ON_ERROR_STOP=1"],
                            input="\n".join(statements()), text=True, stdout=subprocess.PIPE, check=True).stdout
    sections = {}
    for item in output.split("##")[1:]:
        label, value = item.strip().split("\n", 1)
        sections[label] = json.loads(value)

    report = {"engine": sections["engine"], "fixtureVectors": 48 * 2 * 80, "cases": {}}
    for name, _, pinned, _ in CASES:
        indexes = sorted(set(used_indexes(sections["plan_" + name][0]["Plan"])))
        rows = sections["rows_" + name]
        assert len(rows["keys"]) == 20 and len(set(rows["keys"])) == 20, name
        assert rows["versions"] == ([1] if pinned else [2]), name
        if pinned:
            assert rows["papers"] == ["9200.0006"], name
        else:
            assert ("passages_embedding_hnsw" in indexes) == (name != "exact_global"), name
            assert rows["fallback"] == (name == "hnsw_global_underfill"), name
        report["cases"][name] = {"executedIndexes": indexes, "candidates": len(rows["keys"]),
                                 "versions": rows["versions"], "exactFallback": rows["fallback"]}
    assert sections["rows_hnsw_global_underfill"]["keys"] == sections["rows_exact_global"]["keys"]
    report["underfillMatchedExactOrder"] = True
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
