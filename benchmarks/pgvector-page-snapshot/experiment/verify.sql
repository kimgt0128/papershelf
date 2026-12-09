-- Post-ingest only. All 64 query vectors come from the measured table.
CREATE TEMP TABLE probes AS
SELECT row_number() OVER (ORDER BY sample_key, row_key) AS probe, row_key, embedding
FROM (
    SELECT ROW(paper_id, version, paragraph_id, start_offset)::text AS row_key, embedding,
           md5('8401:' || ROW(paper_id, version, paragraph_id, start_offset)::text) AS sample_key
    FROM passages ORDER BY sample_key, row_key LIMIT 64
) AS sample;
SET hnsw.ef_search = 64;
SET enable_seqscan = off;
SET enable_bitmapscan = off;
SET enable_indexscan = on;
CREATE TEMP TABLE approximate AS
SELECT q.probe, nearest.* FROM probes q CROSS JOIN LATERAL (
    SELECT row_key, distance FROM (
        SELECT ROW(paper_id, version, paragraph_id, start_offset)::text AS row_key,
               embedding <=> q.embedding AS distance
        FROM passages ORDER BY embedding <=> q.embedding LIMIT 11
    ) AS candidates WHERE row_key <> q.row_key ORDER BY distance, row_key LIMIT 10
) AS nearest;
SET enable_seqscan = on;
SET enable_indexscan = off;
CREATE TEMP TABLE cutoffs AS
SELECT q.probe, exact.distance FROM probes q CROSS JOIN LATERAL (
    SELECT embedding <=> q.embedding AS distance
    FROM passages WHERE ROW(paper_id, version, paragraph_id, start_offset)::text <> q.row_key
    ORDER BY (embedding <=> q.embedding) + 0 OFFSET 9 LIMIT 1
) AS exact;
SELECT json_build_object(
    'queries', (SELECT count(*) FROM probes),
    'fingerprint', (SELECT md5(string_agg(row_key, ',' ORDER BY probe)) FROM probes),
    'count', count(*), 'uniqueNeighbors', count(DISTINCT (a.probe, a.row_key)),
    'hits', count(*) FILTER (WHERE a.distance <= c.distance)
) FROM approximate a JOIN cutoffs c USING (probe);
