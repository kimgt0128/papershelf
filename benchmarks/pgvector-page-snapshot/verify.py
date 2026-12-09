"""Check KNN results and exercise disk inserts with concurrent readers, updates and VACUUM."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import re
import secrets
import subprocess
import time

IMAGE = "papershelf/pgvector-page-snapshot:0.8.7-"
TYPES = (
    ("dense", "vector(384)", "vector_cosine_ops", "<=>", "x"),
    ("half", "halfvec(384)", "halfvec_l2_ops", "<->", "x::halfvec(384)"),
    ("sparse", "sparsevec(384)", "sparsevec_l2_ops", "<->", "x::sparsevec(384)"),
    ("bits", "bit(384)", "bit_hamming_ops", "<~>", "binary_quantize(x)"),
)
VECTOR = """
CREATE FUNCTION v(seed int) RETURNS vector LANGUAGE SQL IMMUTABLE AS
$$ SELECT array_agg(sin(seed * 0.011 + d) + cos(seed * (d + 1) * 0.019) ORDER BY d)::vector
   FROM generate_series(1,384) d $$;
"""


def docker(*args, sql=None):
    return subprocess.check_output(["docker", *args], text=True, input=sql).strip()


def psql(cid, statement):
    return docker("exec", "-i", cid, "psql", "-XqAt", "-v", "ON_ERROR_STOP=1", "-U", "postgres",
                  "-d", "postgres", "-f", "-", sql=statement)


def index_knn(cid, table, op, expr, digest):
    # Return ordered distances instead of IDs to permit ties (notably in Hamming distance).
    q = expr.replace("x", "v(7000 + q)")
    top = f"SELECT id, value {op} ({q}) AS d FROM {table} ORDER BY value {op} ({q}) LIMIT 10"
    sql = f"""SELECT q, count(DISTINCT id), array_agg(d ORDER BY d) FROM generate_series(1,16) q
              CROSS JOIN LATERAL ({top}) t GROUP BY q ORDER BY q;"""
    knn = "SET enable_seqscan=off; SET hnsw.ef_search=1000; "
    plan = json.loads(psql(cid, knn + "EXPLAIN (FORMAT JSON, COSTS OFF) " +
                           top.replace("7000 + q", "7001")))[0]["Plan"]
    assert "Index Scan" in json.dumps(plan) and table+"_hnsw" in json.dumps(plan), plan
    exact = psql(cid, "SET enable_indexscan=off; SET enable_bitmapscan=off; "+sql)
    approximate = psql(cid, knn+sql)
    assert all(row.split("|")[1] == "10" for row in approximate.splitlines())
    assert approximate == exact and len(approximate.splitlines()) == 16, table
    digest.update(exact.encode())
    return len(approximate.splitlines()) * 10


def concurrent_edits(cid):
    writer = "SET application_name='page_writer';\n"
    # Each statement commits before the next one, leaving obsolete versions for VACUUM.
    for n in range(10):
        writer += f"UPDATE dense SET value=v(id + {10000+n*100}) WHERE id BETWEEN 25 AND 48;\n"
        writer += f"DELETE FROM dense WHERE id={n+1}; INSERT INTO dense VALUES ({n+1},v({n+2000}));\n"
    reader = "SET application_name='page_reader'; SET enable_seqscan=off; SET hnsw.ef_search=200;\n"
    reader += "\n".join(
        f"SELECT count(DISTINCT id) FROM (SELECT id FROM dense ORDER BY value <=> v({9900+i}) LIMIT 10) s;"
        for i in range(100))
    vacuum = "SET application_name='page_vacuum';\n" + "VACUUM dense;\nSELECT pg_sleep(0.015);\n"*16
    with ThreadPoolExecutor(3) as workers:
        jobs = [workers.submit(psql, cid, q) for q in (writer, reader, vacuum)]
        sessions = set()
        while not all(job.done() for job in jobs):
            names = psql(cid, """SELECT application_name FROM pg_stat_activity WHERE state='active'
              AND application_name IN ('page_writer','page_reader','page_vacuum')
              AND query NOT LIKE 'SELECT pg_sleep%' ORDER BY application_name;""").splitlines()
            if len(names) > 1:
                sessions.add(",".join(names))
        _, counts, _ = [job.result() for job in jobs]
    assert counts.splitlines() == ["10"]*100
    psql(cid, "VACUUM (ANALYZE) dense;")
    return sorted(sessions)


def diagnostic_scope(cid):
    def records():
        logs = subprocess.check_output(["docker", "logs", cid], text=True, stderr=subprocess.STDOUT)
        return re.findall(r"PGV_PAGE_PROFILE loads=(\d+) distance_calls=(\d+) acquire_ns=(\d+) held_ns=(\d+)", logs)

    psql(cid, VECTOR + """CREATE TABLE probe (value vector(384));
      CREATE INDEX probe_hnsw ON probe USING hnsw(value vector_cosine_ops);
      INSERT INTO probe SELECT v(i) FROM generate_series(1,96) i;""")
    inserted = records()
    assert len(inserted) == 1
    loads, calls, acquire, held = map(int, inserted[0])
    assert loads == calls and min(calls, acquire, held) > 0
    psql(cid, """SET enable_seqscan=off; SELECT value FROM probe ORDER BY value <=> v(1) LIMIT 5;
      DELETE FROM probe WHERE value=v(1) OR value=v(2); VACUUM probe;""")
    assert records() == inserted
    return dict(insertCandidateLoads=loads, newRecordsFromSelectDeleteVacuum=0)


def verify(variant):
    tag = IMAGE+variant
    cid = docker("run", "-d", "--rm", "--network", "none", "--tmpfs", "/var/lib/postgresql/data",
                 "-e", "POSTGRES_PASSWORD="+secrets.token_hex(18), tag)
    try:
        for _ in range(100):
            ready = subprocess.run(["docker","exec",cid,"pg_isready","-h","127.0.0.1","-U","postgres"],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            if not ready.returncode:
                break
            time.sleep(.2)
        else:
            raise TimeoutError("PostgreSQL startup")
        version = psql(cid,"CREATE EXTENSION vector; SELECT extversion FROM pg_extension WHERE extname='vector';")
        assert version == "0.8.7"
        if variant.endswith("-diag"):
            return diagnostic_scope(cid)
        psql(cid,VECTOR)
        before,after=hashlib.sha256(),hashlib.sha256()
        matches={}
        for t,ty,opc,op,expr in TYPES:
            psql(cid,f"""CREATE TABLE {t}(id int PRIMARY KEY,value {ty});
              CREATE INDEX {t}_hnsw ON {t} USING hnsw(value {opc}) WITH(m=16,ef_construction=96);
              INSERT INTO {t} SELECT i, {expr.replace('x','v(i)')} FROM generate_series(1,180) i;
              INSERT INTO {t} SELECT i, {expr.replace('x','v(88)')} FROM generate_series(181,208) i;
              INSERT INTO {t} VALUES (209,NULL); ANALYZE {t};""")
            matches[t]=index_knn(cid,t,op,expr,before)
        overlaps=concurrent_edits(cid)
        assert overlaps, "no overlapping work observed"
        psql(cid,"DELETE FROM dense WHERE id BETWEEN 130 AND 180; VACUUM dense;")
        psql(cid,"INSERT INTO dense SELECT i,v(i+4000) FROM generate_series(130,180) i;")
        after_matches=index_knn(cid,"dense","<=>","x",after)
        duplicates=int(psql(cid,"""SET enable_seqscan=off; SET hnsw.ef_search=1000;
            SELECT count(DISTINCT id) FROM (SELECT id,value FROM dense ORDER BY value <=> v(88) LIMIT 29) t
            WHERE value=v(88);"""))
        assert duplicates==29 and psql(cid,"SELECT count(*) FROM dense;")=="209"
        return dict(version=version,imageId=docker("inspect","-f","{{.Image}}",cid),
                    librarySha256=docker("exec",cid,"sha256sum","/usr/lib/postgresql/17/lib/vector.so").split()[0],
                    matches=matches, initialResultSha256=before.hexdigest(), postVacuumMatches=after_matches,
                    postVacuumResultSha256=after.hexdigest(), duplicateIds=duplicates,
                    overlapObserved=overlaps, readerQueries=100, updateRounds=10, concurrentVacuumPasses=16)
    finally:
        docker("stop", cid)


if __name__ == "__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output",type=Path)
    args=parser.parse_args()
    results={v:verify(v) for v in ("upstream","snapshot")}
    for key in ("initialResultSha256","postVacuumResultSha256"):
        assert results["upstream"][key]==results["snapshot"][key],key
    results["diagnosticScope"]={v:verify(v+"-diag") for v in ("upstream","snapshot")}
    args.output.write_text(json.dumps(results,indent=2)+"\n")
    print(json.dumps(results,indent=2))
