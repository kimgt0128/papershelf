package io.github.kimgt0128.papershelf.index;

import io.github.kimgt0128.papershelf.corpus.CorpusManifest;
import java.io.BufferedWriter;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.FileAlreadyExistsException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.List;
import org.springframework.ai.embedding.EmbeddingModel;

/** Exports source-order batches as a stable reference using the service's parser, chunker and model. */
public final class CorpusVectorExport {
    private static final int EMBED_BATCH = 16;

    public static void main(String[] args) throws Exception {
        if (args.length < 2 || args.length > 3) {
            throw new IllegalArgumentException("Usage: exportVectors <shard-dir> <new-output.tsv> [model-dir]");
        }
        Path shard = Path.of(args[0]).toAbsolutePath().normalize();
        Path output = Path.of(args[1]).toAbsolutePath().normalize();
        Path modelDir = Path.of(args.length == 3 ? args[2] : "models/minilm");
        if (Files.exists(output)) throw new FileAlreadyExistsException(output.toString());
        var papers = new CorpusManifest(shard.getParent()).papers(shard.getFileName().toString());
        var config = new MiniLmConfiguration();
        var parser = new PaperHtmlParser();
        Files.createDirectories(output.getParent());
        Path staging = Files.createTempFile(output.getParent(), ".papershelf-vectors-", ".tmp");
        int total = 0;
        try {
            try (var tokenizer = config.tokenizer(modelDir);
                 var model = config.embeddingModel(modelDir);
                 var writer = Files.newBufferedWriter(staging, StandardCharsets.UTF_8)) {
                model.afterPropertiesSet();
                var chunker = new SectionAwareChunker(tokenizer);
                for (var paper : papers) {
                    var paragraphs = parser.parse(Files.readString(paper.html()), paper.source());
                    var chunks = chunker.split(paragraphs);
                    writeChunks(writer, paper.id() + "v" + paper.version(), chunks, model);
                    total += chunks.size();
                    System.out.printf("%s v%d: %d paragraphs, %d vectors%n",
                            paper.id(), paper.version(), paragraphs.size(), chunks.size());
                }
            }
            Files.move(staging, output);
        } finally {
            Files.deleteIfExists(staging);
        }
        System.out.printf("Exported %d papers, %d vectors to %s%n", papers.size(), total, output);
    }

    private static void writeChunks(BufferedWriter out, String paper, List<SectionAwareChunker.Chunk> chunks,
            EmbeddingModel model) throws IOException {
        for (int start = 0; start < chunks.size(); start += EMBED_BATCH) {
            var batch = chunks.subList(start, Math.min(start + EMBED_BATCH, chunks.size()));
            var vectors = model.embed(batch.stream().map(SectionAwareChunker.Chunk::text).toList());
            if (vectors.size() != batch.size()) throw new IOException("Incomplete embedding batch for " + paper);
            for (int i = 0; i < batch.size(); i++) {
                var chunk = batch.get(i);
                var row = new StringBuilder().append(paper).append(':')
                        .append(chunk.paragraphId()).append(':').append(chunk.startOffset()).append('\t');
                float[] vector = vectors.get(i);
                if (vector.length != 384) throw new IOException("Unexpected MiniLM dimensions: " + vector.length);
                for (int d = 0; d < vector.length; d++) {
                    if (!Float.isFinite(vector[d])) throw new IOException("Non-finite vector value for " + paper);
                    if (d > 0) row.append(' ');
                    row.append(vector[d]);
                }
                out.write(row.toString());
                out.newLine();
            }
        }
    }
}
