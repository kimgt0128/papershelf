package io.github.kimgt0128.papershelf.index;

import ai.djl.huggingface.tokenizers.HuggingFaceTokenizer;
import io.github.kimgt0128.papershelf.corpus.CorpusManifest;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardOpenOption;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.List;

import static io.github.kimgt0128.papershelf.index.SectionAwareChunker.Strategy.BISECT;
import static io.github.kimgt0128.papershelf.index.SectionAwareChunker.Strategy.WINDOW;

/** Counts production chunks on full HTML documents, without loading an embedding model. */
public final class CorpusChunkCounts {
    private static final int BATCH = 16;
    record Length(int chars, int tokens) {}

    static final class Counts {
        long chunks, tokens, paddedOriginal, paddedBucketed;

        void addPaper(List<SectionAwareChunker.Chunk> parts, HuggingFaceTokenizer tokenizer) {
            var lengths = new ArrayList<Length>(parts.size());
            for (var part : parts) {
                int count = tokenizer.encode(part.text(), true, false).getIds().length;
                lengths.add(new Length(part.text().length(), count));
                tokens += count;
            }
            chunks += parts.size();
            paddedOriginal += paddedPositions(lengths);
            // Mirror PassageVectorWriter.embedWindow. The window resets at each paper boundary.
            for (int i = 0; i < lengths.size(); i += 4 * BATCH) {
                var window = lengths.subList(i, Math.min(i + 4 * BATCH, lengths.size()));
                if (window.size() > BATCH) window.sort(Comparator.comparingInt(Length::chars));
                paddedBucketed += paddedPositions(window);
            }
        }

        static long paddedPositions(List<Length> lengths) {
            long result = 0;
            for (int i = 0; i < lengths.size(); i += BATCH) {
                int end = Math.min(i + BATCH, lengths.size());
                int longest = 0;
                for (int j = i; j < end; j++) longest = Math.max(longest, lengths.get(j).tokens());
                result += (long) longest * (end - i);
            }
            return result;
        }
    }

    public static void main(String[] args) throws Exception {
        if (args.length < 2 || args.length > 3)
            throw new IllegalArgumentException("Usage: countChunks <shard-dir> <new-output.csv> [model-dir]");
        Path shard = Path.of(args[0]).toAbsolutePath().normalize();
        Path output = Path.of(args[1]).toAbsolutePath().normalize();
        Path model = Path.of(args.length == 3 ? args[2] : "models/minilm");
        String name = shard.getFileName().toString();
        var papers = new CorpusManifest(shard.getParent()).papers(name);
        var parser = new PaperHtmlParser();
        try (var tokenizer = new MiniLmConfiguration().tokenizer(model)) {
            var profiles = List.of(
                    new SectionAwareChunker(tokenizer, 256, 0, BISECT),
                    new SectionAwareChunker(tokenizer, 256, 0, WINDOW),
                    new SectionAwareChunker(tokenizer, 256, 64, WINDOW),
                    new SectionAwareChunker(tokenizer, 128, 32, WINDOW));
            var counts = profiles.stream().map(profile -> new Counts()).toList();
            long paragraphCount = 0;
            for (var paper : papers) {
                var paragraphs = parser.parse(Files.readString(paper.html()), paper.source());
                paragraphCount += paragraphs.size();
                for (int i = 0; i < profiles.size(); i++)
                    counts.get(i).addPaper(profiles.get(i).split(paragraphs), tokenizer);
            }
            var rows = new ArrayList<String>();
            rows.add("shard,papers,parsed_paragraphs,profile,chunks,input_tokens,padded_window1_batch16,padded_window4_batch16");
            for (int i = 0; i < profiles.size(); i++) {
                var profile = counts.get(i);
                rows.add("%s,%d,%d,%s,%d,%d,%d,%d".formatted(name, papers.size(), paragraphCount,
                        profiles.get(i).profile(), profile.chunks, profile.tokens,
                        profile.paddedOriginal, profile.paddedBucketed));
            }
            Files.createDirectories(output.getParent());
            Files.write(output, rows, StandardOpenOption.CREATE_NEW, StandardOpenOption.WRITE);
        }
    }
}
