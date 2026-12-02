package io.github.kimgt0128.papershelf.index;

import java.util.ArrayList;
import java.util.List;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.CsvSource;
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
        when(chunker.split(paragraphs)).thenReturn(List.of(new SectionAwareChunker.Chunk(1, 0, "a", 3),
                new SectionAwareChunker.Chunk(1, 2, "b", 3), new SectionAwareChunker.Chunk(1, 4, "c", 3)));
        when(model.embed(List.of("a", "b"))).thenReturn(List.of(new float[]{1}, new float[]{2}));
        when(model.embed(List.of("c"))).thenReturn(List.of(new float[]{3}));

        new PassageVectorWriter(chunker, model, jdbc, 2, 1, PassageVectorWriter.SortBy.CHARACTERS)
                .index("paper", 1, paragraphs);

        var sequence = inOrder(model, jdbc);
        sequence.verify(model).embed(List.of("a", "b"));
        sequence.verify(jdbc).batchUpdate(contains("INSERT INTO passages"), anyList());
        sequence.verify(model).embed(List.of("c"));
        sequence.verify(jdbc).batchUpdate(contains("INSERT INTO passages"), anyList());
    }

    @ParameterizedTest
    @CsvSource({
            "2,CHARACTERS,?! is,word training,... I",
            "4,CHARACTERS,I ?!,is ...,word training",
            "2,TOKENS,training word,is ?!,... I",
            "4,TOKENS,training word,is I,?! ..."
    })
    void groupsWithinEachWindowAndWritesTheRightVectorInSourceOrder(int windowBatches,
            PassageVectorWriter.SortBy sortBy, String first, String second, String third) {
        var chunker = mock(SectionAwareChunker.class);
        var model = mock(EmbeddingModel.class);
        var jdbc = mock(JdbcTemplate.class);
        var texts = List.of("training", "?!", "word", "is", "...", "I");
        var tokens = List.of(3, 4, 3, 3, 5, 3);
        var chunks = new ArrayList<SectionAwareChunker.Chunk>();
        for (int i = 0; i < texts.size(); i++) {
            chunks.add(new SectionAwareChunker.Chunk(i + 1, i, texts.get(i), tokens.get(i)));
        }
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

        new PassageVectorWriter(chunker, model, jdbc, 2, windowBatches, sortBy).index("paper", 1, List.of());

        assertThat(batches).containsExactly(List.of(first.split(" ")), List.of(second.split(" ")),
                List.of(third.split(" ")));
        assertThat(inserted).hasSize(texts.size());
        for (int i = 0; i < texts.size(); i++) {
            String text = texts.get(i);
            assertThat(inserted.get(i)).containsExactly("paper", 1, i + 1, i, text, "[" + (float) text.charAt(0) + "]");
        }
    }
}
