-- Earlier PaperShelf versions encoded all passages with the pinned MiniLM and bisect chunker.
-- An alternate dimension requires a fresh database; old vectors must never be relabeled.
DO $$
BEGIN
    IF ${papershelfDimensions} NOT IN (384, 1536) THEN
        RAISE EXCEPTION 'Supported embedding dimensions are 384 and 1536';
    END IF;
    IF ${papershelfDimensions} = 1536 THEN
        IF EXISTS (SELECT 1 FROM passages) THEN
            RAISE EXCEPTION 'Use an empty experiment database to change embedding dimensions';
        END IF;
        DROP INDEX passages_embedding_hnsw;
        ALTER TABLE passages ALTER COLUMN embedding TYPE vector(1536) USING embedding::vector(1536);
        CREATE INDEX passages_embedding_hnsw ON passages USING hnsw (embedding vector_cosine_ops);
    END IF;
END
$$;

CREATE TABLE passage_index_profile (
    singleton boolean PRIMARY KEY CHECK (singleton),
    profile text NOT NULL
);
INSERT INTO passage_index_profile (singleton, profile)
SELECT true, '384/BISECT/256/0/e3dde332c13808c718680e7bf74a574e7e5d06f55bd6e1527e51509dcb8206f3/da0e79933b9ed51798a3ae27893d3c5fa4a201126cef75586296df9b4d2c62a0'
WHERE EXISTS (SELECT 1 FROM passages);
