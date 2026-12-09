"""Shared HTTP timing, host snapshots and stored-vector checks for the two sweeps."""
import hashlib
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from itertools import combinations
from types import SimpleNamespace

from layout import REPO
sys.path.insert(0, str(REPO / "scripts"))
from bench_service import api, track_ingest
from jvm_metrics import JvmMetrics


def cmd(*args):
    return subprocess.check_output(args, text=True).strip()

def save(path, obj):
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n")

def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()

def host_state():
    def collect(*args):
        try:
            return subprocess.check_output(args, text=True, stderr=subprocess.STDOUT, timeout=3).strip()
        except (OSError, subprocess.SubprocessError) as error:
            return str(error)
    return dict(utc=datetime.now(timezone.utc).isoformat(), loadAverage=os.getloadavg(),
                power=collect("pmset","-g","batt"), thermal=collect("pmset","-g","therm"),
                swap=collect("sysctl","-n","vm.swapusage"))

def submit(base, shard):
    options = SimpleNamespace(base=base, shard=[shard], timeout=30, job_timeout=1200)
    start = time.monotonic()
    jobs = track_ingest(options, start)
    elapsed = (time.monotonic() - start) * 1000
    assert len(jobs) == 1 and jobs[0]["status"] == "COMPLETED" and not jobs[0].get("pollErrors"), jobs
    return elapsed, jobs[0]

def compare_vectors(name, databases, output):
    # COPY in primary-key order; pgvector binary starts with int16 dimension and int16 zero.
    # Comparisons use float64 so cosine differences near 1 do not vanish to float32 rounding.
    import numpy as np
    snapshots = {}
    for trial, database in databases.items():
        query = """COPY (SELECT paper_id,version,paragraph_id,start_offset,md5(text),
                     encode(vector_send(embedding),'hex') FROM passages
                     ORDER BY paper_id COLLATE "C",version,paragraph_id,start_offset) TO STDOUT"""
        raw = subprocess.check_output(["docker","exec",name,"psql","-XqAt","-v","ON_ERROR_STOP=1",
                                       "-U","papershelf","-d",database,"-c",query])
        keys, texts = [], []
        vectors = np.empty((11264,384), dtype=np.float64)
        count = 0
        for i, line in enumerate(raw.splitlines()):
            paper,version,paragraph,offset,md5,digits=line.split(b"\t")
            keys.append((paper,version,paragraph,offset))
            texts.append(md5)
            data = bytes.fromhex(digits.decode("ascii"))
            assert data[:4] == bytes.fromhex("01800000") and len(data) == 1540
            vectors[i,:] = np.frombuffer(data,dtype=">f4",offset=4)
            count += 1
        assert count == len(set(keys)) == 11264 and np.isfinite(vectors).all()
        snapshots[trial]=(keys,texts,vectors)
    pairs = []
    for left,right in combinations(databases,2):
        keys, texts, a = snapshots[left]
        other_keys, other_texts, b = snapshots[right]
        assert keys == other_keys and texts == other_texts
        norms = np.linalg.norm(a,axis=1)*np.linalg.norm(b,axis=1)
        assert np.min(norms) > 0
        cosine = np.clip(np.einsum("ij,ij->i",a,b)/norms,-1,1)
        error = np.max(np.abs(a-b),axis=1)
        pairs.append(dict(left=left, right=right, matchingKeys=len(keys), matchingTextHashes=len(texts),
                          changedVectors=int(np.count_nonzero(error)), minCosine=float(np.min(cosine)),
                          meanCosine=float(np.mean(cosine)), maxAbsCoordinateError=float(np.max(error))))
    save(output / "vector-comparisons.json",pairs)
