package io.github.kimgt0128.papershelf.index;

import io.github.kimgt0128.papershelf.corpus.CorpusManifest;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardOpenOption;
import java.util.stream.Collectors;

/** Profile the full paper text and the exact 256/64 workload without embedding it. */
public final class CorpusWorkloadProfile {
    public static void main(String[] args) throws Exception {
        if (args.length < 2 || args.length > 3)
            throw new IllegalArgumentException("Usage: profileWorkload <shard-dir> <new-output.csv> [model-dir]");
        Path shard = Path.of(args[0]).toAbsolutePath().normalize();
        Path output = Path.of(args[1]).toAbsolutePath().normalize();
        Path model = Path.of(args.length == 3 ? args[2] : "models/minilm");
        var papers = new CorpusManifest(shard.getParent()).papers(shard.getFileName().toString());
        var parser = new PaperHtmlParser();
        Files.createDirectories(output.getParent());
        try (var tokenizer = new MiniLmConfiguration().tokenizer(model);
                var writer = Files.newBufferedWriter(output, StandardOpenOption.CREATE_NEW, StandardOpenOption.WRITE)) {
            var chunker = new SectionAwareChunker(tokenizer, 256, 64, SectionAwareChunker.Strategy.WINDOW);
            writer.write("paper_id,version,html_bytes,paragraphs,body_tokens,chunks,embedding_input_tokens,padded_positions\n");
            for (var paper : papers) {
                var paragraphs = parser.parse(Files.readString(paper.html()), paper.source());
                String body = paragraphs.stream().map(PaperParagraph::text).collect(Collectors.joining("\n\n"));
                int bodyTokens = tokenizer.encode(body, false, false).getIds().length;
                var counts = new CorpusChunkCounts.Counts();
                counts.addPaper(chunker.split(paragraphs), tokenizer);
                writer.write("%s,%d,%d,%d,%d,%d,%d,%d%n".formatted(paper.id(), paper.version(), Files.size(paper.html()),
                        paragraphs.size(), bodyTokens, counts.chunks, counts.tokens, counts.paddedBucketed));
            }
        }
    }
}
