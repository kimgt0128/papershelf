package io.github.kimgt0128.papershelf.index;

import io.github.kimgt0128.papershelf.logging.LogStage;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Comparator;
import java.util.List;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.ai.embedding.EmbeddingModel;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Component;
import org.springframework.transaction.annotation.Transactional;

@Component
public class PassageVectorWriter {
    public enum SortBy { CHARACTERS, TOKENS }
    private static final Logger log = LoggerFactory.getLogger(PassageVectorWriter.class);
    private final SectionAwareChunker chunker;
    private final EmbeddingModel model;
    private final JdbcTemplate jdbc;
    private final int batchSize;
    private final int windowSize;
    private final SortBy sortBy;

    private static final class BatchTotals {
        int calls;
        long inputTokens;
        long modelInputSlots;
    }

    public PassageVectorWriter(SectionAwareChunker chunker, EmbeddingModel model, JdbcTemplate jdbc,
            @Value("${papershelf.embedding-batch-size:16}") int batchSize,
            @Value("${papershelf.embedding-window-batches:8}") int windowBatches,
            @Value("${papershelf.embedding-sort-by:CHARACTERS}") SortBy sortBy) {
        if (batchSize < 1 || windowBatches < 1)
            throw new IllegalArgumentException("embedding-batch-size and embedding-window-batches must be positive");
        this.chunker = chunker;
        this.model = model;
        this.jdbc = jdbc;
        this.batchSize = batchSize;
        this.windowSize = Math.multiplyExact(batchSize, windowBatches);
        this.sortBy = sortBy;
    }

    @LogStage("index")
    @Transactional
    public void index(String paper, int version, List<PaperParagraph> paragraphs) {
        // The same version can appear in different shards. Recheck after obtaining
        // its lock so only the first worker encodes it. All batches commit together.
        jdbc.queryForObject("SELECT version FROM paper_versions WHERE paper_id=? AND version=? FOR NO KEY UPDATE",
                Integer.class, paper, version);
        if (Boolean.TRUE.equals(jdbc.queryForObject(
                "SELECT EXISTS(SELECT 1 FROM passages WHERE paper_id=? AND version=?)",
                Boolean.class, paper, version))) return;
        var chunks = chunker.split(paragraphs);
        if (chunks.isEmpty()) throw new IllegalArgumentException("No passages to index");
        long embeddingNanos = 0;
        long writeNanos = 0;
        var totals = new BatchTotals();
        for (int start = 0; start < chunks.size();) {
            int end = start + Math.min(windowSize, chunks.size() - start);
            var window = chunks.subList(start, end);
            long started = System.nanoTime();
            var vectors = embedWindow(window, totals);
            embeddingNanos += System.nanoTime() - started;
            writeNanos += writeWindow(paper, version, window, vectors);
            start = end;
        }
        log.atInfo().addKeyValue("paper_id", paper).addKeyValue("version", version)
                .addKeyValue("batch_size", batchSize).addKeyValue("window_batches", windowSize / batchSize)
                .addKeyValue("sort_by", sortBy.name()).addKeyValue("model_calls", totals.calls)
                .addKeyValue("input_tokens", totals.inputTokens).addKeyValue("model_input_slots", totals.modelInputSlots)
                .addKeyValue("padding_slots", totals.modelInputSlots - totals.inputTokens)
                .addKeyValue("chunks", chunks.size()).addKeyValue("embedding_ms", embeddingNanos / 1_000_000.0)
                .addKeyValue("jdbc_batch_ms", writeNanos / 1_000_000.0).log("paper.index.batches");
    }

    private float[][] embedWindow(List<SectionAwareChunker.Chunk> window, BatchTotals totals) {
        var order = new ArrayList<Integer>(window.size());
        for (int i = 0; i < window.size(); i++) order.add(i);
        if (window.size() > batchSize) {
            order.sort(Comparator.comparingInt(i -> sortBy == SortBy.TOKENS
                    ? window.get(i).tokenCount() : window.get(i).text().length()));
        }
        float[][] vectors = new float[window.size()][];
        for (int start = 0; start < order.size();) {
            int end = start + Math.min(batchSize, order.size() - start);
            var group = order.subList(start, end);
            var texts = new ArrayList<String>(group.size());
            int longest = 0;
            for (int index : group) {
                var chunk = window.get(index);
                texts.add(chunk.text());
                totals.inputTokens += chunk.tokenCount();
                longest = Math.max(longest, chunk.tokenCount());
            }
            totals.modelInputSlots += (long) longest * texts.size();
            totals.calls++;
            var encoded = model.embed(texts);
            if (encoded.size() != group.size()) throw new IllegalStateException("Embedding count mismatch");
            for (int i = 0; i < group.size(); i++) vectors[group.get(i)] = encoded.get(i);
            start = end;
        }
        return vectors;
    }

    private long writeWindow(String paper, int version, List<SectionAwareChunker.Chunk> chunks, float[][] vectors) {
        long writeNanos = 0;
        for (int start = 0; start < chunks.size();) {
            int end = start + Math.min(batchSize, chunks.size() - start);
            var rows = new ArrayList<Object[]>(end - start);
            for (int i = start; i < end; i++) {
                var chunk = chunks.get(i);
                rows.add(new Object[]{paper, version, chunk.paragraphId(), chunk.startOffset(),
                        chunk.text(), Arrays.toString(vectors[i])});
            }
            long started = System.nanoTime();
            jdbc.batchUpdate("""
                    INSERT INTO passages (paper_id, version, paragraph_id, start_offset, text, embedding)
                    VALUES (?, ?, ?, ?, ?, ?::vector)
                    """, rows);
            writeNanos += System.nanoTime() - started;
            start = end;
        }
        return writeNanos;
    }
}
