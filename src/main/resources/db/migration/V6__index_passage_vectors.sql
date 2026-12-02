CREATE INDEX passages_embedding_hnsw ON passages USING hnsw (embedding vector_cosine_ops);
