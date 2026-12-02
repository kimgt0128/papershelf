package io.github.kimgt0128.papershelf.index;

import java.nio.file.Path;
import java.util.List;
import org.junit.jupiter.api.Test;
import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatIllegalArgumentException;

class SectionAwareChunkerTest {
    @Test
    void tokenWindowsRepeatExactlyTheRequestedNumberOfWholeWordTokens() throws Exception {
        try (var tokenizer = new MiniLmConfiguration().tokenizer(Path.of("models/minilm"))) {
            var text = "word ".repeat(510);
            var chunker = new SectionAwareChunker(tokenizer, 256, 64, SectionAwareChunker.Strategy.WINDOW);
            var chunks = chunker.split(List.of(new PaperParagraph(1, "Results", text, "source#1")));
            assertThat(chunks).extracting(SectionAwareChunker.Chunk::startOffset)
                    .containsExactly(0, 190 * 5, 380 * 5);
            assertThat(chunks.getFirst().text()).isEqualTo("word ".repeat(254));
            assertThat(chunks.get(1).text().length() + chunks.get(1).startOffset()
                    - chunks.getLast().startOffset()).isEqualTo(64 * 5);
        }
    }

    @Test
    void zeroOverlapWindowsPreserveTheSourceOffsetsAndUnicodeText() throws Exception {
        try (var tokenizer = new MiniLmConfiguration().tokenizer(Path.of("models/minilm"))) {
            var text = "  😀 한글 MPI_Allreduce and parallel insertions on GPUs. ".repeat(16);
            var chunker = new SectionAwareChunker(tokenizer, 20, 0, SectionAwareChunker.Strategy.WINDOW);
            var chunks = chunker.split(List.of(new PaperParagraph(3, "Results", text, "source#3")));
            assertThat(chunks.size()).isGreaterThan(1);
            var restored = new StringBuilder();
            for (var chunk : chunks) {
                assertThat(chunk.startOffset()).isEqualTo(restored.length());
                assertThat(tokenizer.encode(chunk.text(), true, false).getIds().length).isLessThanOrEqualTo(20);
                restored.append(chunk.text());
            }
            assertThat(restored.toString()).isEqualTo(text);
        }
    }

    @Test
    void rejectsProfilesThatCannotAdvance() {
        assertThatIllegalArgumentException().isThrownBy(() ->
                new SectionAwareChunker(null, 32, 30, SectionAwareChunker.Strategy.WINDOW));
        assertThatIllegalArgumentException().isThrownBy(() ->
                new SectionAwareChunker(null, 256, 64, SectionAwareChunker.Strategy.BISECT));
    }

    @Test
    void longParagraphRetainsEveryCharacterAndFitsTheActualTokenizer() throws Exception {
        try (var tokenizer = new MiniLmConfiguration().tokenizer(Path.of("models/minilm"))) {
            var text = "MPI_Allreduce measurements on 32 nodes. ".repeat(150) + "Last trial.";
            var chunks = new SectionAwareChunker(tokenizer)
                    .split(List.of(new PaperParagraph(47, "Evaluation", text, "source#47")));
            assertThat(chunks.size()).isGreaterThan(1);
            var restored = new StringBuilder();
            for (var chunk : chunks) {
                assertThat(chunk.paragraphId()).isEqualTo(47);
                assertThat(chunk.startOffset()).isEqualTo(restored.length());
                assertThat(tokenizer.encode(chunk.text(), true, false).getIds().length).isLessThanOrEqualTo(256);
                restored.append(chunk.text());
            }
            assertThat(restored.toString()).isEqualTo(text);
        }
    }
}
