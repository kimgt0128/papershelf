package io.github.kimgt0128.papershelf.index;

import java.util.ArrayList;
import java.util.List;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;
import org.springframework.ai.embedding.EmbeddingModel;
import org.springframework.jdbc.core.JdbcTemplate;

import static org.mockito.ArgumentMatchers.anyList;
import static org.mockito.ArgumentMatchers.contains;
import static org.mockito.Mockito.*;
import static org.assertj.core.api.Assertions.assertThat;

class PassageVectorWriterTest {
    @Test
    void flushesEachBatchBeforeEncodingTheNextOne() {
        var chunker = mock(SectionAwareChunker.class);
        var model = mock(EmbeddingModel.class);
        var jdbc = mock(JdbcTemplate.class);
        var paragraphs = List.of(new PaperParagraph(1, "", "a b c", "urn:test:1"));
        when(chunker.split(paragraphs)).thenReturn(List.of(new SectionAwareChunker.Chunk(1, 0, "a"),
                new SectionAwareChunker.Chunk(1, 2, "b"), new SectionAwareChunker.Chunk(1, 4, "c")));
        when(model.embed(List.of("a", "b"))).thenReturn(List.of(new float[]{1}, new float[]{2}));
        when(model.embed(List.of("c"))).thenReturn(List.of(new float[]{3}));

        new PassageVectorWriter(chunker, model, jdbc, 2, 1).index("paper", 1, paragraphs);

        var sequence = inOrder(model, jdbc);
        sequence.verify(model).embed(List.of("a", "b"));
        sequence.verify(jdbc).batchUpdate(contains("INSERT INTO passages"), anyList());
        sequence.verify(model).embed(List.of("c"));
        sequence.verify(jdbc).batchUpdate(contains("INSERT INTO passages"), anyList());
    }

    @ParameterizedTest
    @ValueSource(ints = {2, 4})
    void groupsWithinEachWindowAndWritesTheRightVectorInSourceOrder(int windowBatches) {
        var chunker = mock(SectionAwareChunker.class);
        var model = mock(EmbeddingModel.class);
        var jdbc = mock(JdbcTemplate.class);
        var texts = List.of("aaaaa", "b", "cccc", "dd", "fff", "ee");
        var chunks = new ArrayList<SectionAwareChunker.Chunk>();
        for (int i = 0; i < texts.size(); i++) chunks.add(new SectionAwareChunker.Chunk(i + 1, i, texts.get(i)));
        when(chunker.split(List.of())).thenReturn(chunks);
        var batches = new ArrayList<List<String>>();
        when(model.embed(anyList())).thenAnswer(call -> {
            List<String> batch = call.getArgument(0);
            batches.add(batch);
            return batch.stream().map(text -> new float[]{text.charAt(0)}).toList();
        });
        var inserted = new ArrayList<Object[]>();
        when(jdbc.batchUpdate(contains("INSERT INTO passages"), anyList())).thenAnswer(call -> {
            List<Object[]> rows = call.getArgument(1);
            assertThat(rows).hasSize(2);
            inserted.addAll(rows);
            return new int[rows.size()];
        });

        new PassageVectorWriter(chunker, model, jdbc, 2, windowBatches).index("paper", 1, List.of());

        var expected = windowBatches == 2
                ? List.of(List.of("b", "dd"), List.of("cccc", "aaaaa"), List.of("fff", "ee"))
                : List.of(List.of("b", "dd"), List.of("ee", "fff"), List.of("cccc", "aaaaa"));
        assertThat(batches).isEqualTo(expected);
        assertThat(inserted).hasSize(texts.size());
        for (int i = 0; i < texts.size(); i++) {
            String text = texts.get(i);
            assertThat(inserted.get(i)).containsExactly("paper", 1, i + 1, i, text, "[" + (float) text.charAt(0) + "]");
        }
    }
}
