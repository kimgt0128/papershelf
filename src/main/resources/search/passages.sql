WITH scoped AS NOT MATERIALIZED (
    SELECT p.* FROM passages p
    WHERE (p.paper_id = :paper AND p.version = :version)
       OR (CAST(:paper AS text) IS NULL AND NOT EXISTS (
           SELECT 1 FROM passages newer
           WHERE newer.paper_id = p.paper_id AND newer.version > p.version
       ))
), ann_candidates AS MATERIALIZED (
    SELECT paper_id, version, paragraph_id, start_offset, embedding <=> CAST(:embedding AS vector) AS distance
    FROM scoped WHERE :use_hnsw
    ORDER BY embedding <=> CAST(:embedding AS vector)
    LIMIT 20
), use_exact AS (
    -- A selective paper/version filter can leave the approximate scan underfilled.
    SELECT NOT :use_hnsw OR count(*) < 20 AS enabled FROM ann_candidates
), exact_candidates AS (
    SELECT paper_id, version, paragraph_id, start_offset, embedding <=> CAST(:embedding AS vector) AS distance
    FROM scoped WHERE (SELECT enabled FROM use_exact)
    -- The expression deliberately prevents an approximate index scan in the exact baseline.
    ORDER BY (embedding <=> CAST(:embedding AS vector)) + 0, paper_id, paragraph_id, start_offset
    LIMIT 20
), dense_candidates AS (
    SELECT * FROM ann_candidates WHERE NOT (SELECT enabled FROM use_exact)
    UNION ALL SELECT * FROM exact_candidates
), dense AS (
    SELECT paper_id, version, paragraph_id, start_offset,
           row_number() OVER (ORDER BY distance, paper_id, paragraph_id, start_offset) AS rank
    FROM dense_candidates
), lexical AS (
    SELECT paper_id, version, paragraph_id, start_offset,
           row_number() OVER (ORDER BY ts_rank(keywords, CAST(:terms AS tsquery)) DESC,
               paper_id, paragraph_id, start_offset) AS rank
    FROM scoped WHERE :hybrid AND keywords @@ CAST(:terms AS tsquery)
    ORDER BY rank LIMIT 20
), combined AS (
    SELECT paper_id, version, paragraph_id, start_offset, sum(1.0 / (60 + rank)) AS score
    FROM (SELECT * FROM dense UNION ALL SELECT * FROM lexical) ranks
    GROUP BY paper_id, version, paragraph_id, start_offset
    ORDER BY score DESC, paper_id, paragraph_id, start_offset LIMIT 20
)
SELECT c.paper_id, c.version, c.paragraph_id, c.start_offset, chunk.text,
       parent.text AS paragraph, parent.source_uri, c.score,
       (:use_hnsw AND (SELECT enabled FROM use_exact)) AS exact_fallback
FROM combined c JOIN passages chunk USING (paper_id, version, paragraph_id, start_offset)
JOIN paper_paragraphs parent USING (paper_id, version, paragraph_id)
ORDER BY score DESC, paper_id, paragraph_id, start_offset
