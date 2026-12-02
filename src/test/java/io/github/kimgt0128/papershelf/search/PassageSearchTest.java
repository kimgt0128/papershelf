package io.github.kimgt0128.papershelf.search;

import java.util.List;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.transaction.annotation.Transactional;

import static org.assertj.core.api.Assertions.assertThat;

@SpringBootTest(properties = "papershelf.worker-enabled=false")
@Transactional
class PassageSearchTest {
    @Autowired PaperPassageRetriever retriever;
    @Autowired JdbcTemplate jdbc;

    @Test
    void preservesPinnedVersionsAndReturnsCompleteCandidatesInBothIndexModes() {
        String paper = "9999.32109";
        for (int version : List.of(1, 2)) {
            jdbc.update("INSERT INTO paper_versions VALUES (?, ?, 'hash')", paper, version);
            jdbc.update("""
                    INSERT INTO paper_paragraphs VALUES (?, ?, 1, 'section', 'parent', 'https://example.org')
                    """, paper, version);
            jdbc.update("""
                    INSERT INTO passages (paper_id, version, paragraph_id, start_offset, text, embedding)
                    SELECT ?, ?, 1, i, 'keyword', (ARRAY[1, i]::real[] || array_fill(0::real, ARRAY[382]))::vector
                    FROM generate_series(1, 25) AS i
                    """, paper, version);
        }
        jdbc.execute("SET LOCAL hnsw.ef_search = 1");
        for (SearchRequest.Mode mode : SearchRequest.Mode.values()) {
            var exact = retriever.search(new SearchRequest("keyword", paper, 1, mode));
            assertThat(exact.exactFallback()).isFalse();
            assertThat(exact.candidates()).hasSize(20).allMatch(hit -> hit.version() == 1);
            var ann = retriever.search(new SearchRequest("keyword", paper, 1, mode, SearchRequest.Index.HNSW));
            assertThat(ann.candidates()).hasSize(20).allMatch(hit -> hit.version() == 1);
        }
        jdbc.update("DELETE FROM passages WHERE paper_id=? AND version=2 AND start_offset > 3", paper);
        var shortScope = retriever.search(new SearchRequest("keyword", paper, 2,
                SearchRequest.Mode.HYBRID, SearchRequest.Index.HNSW));
        assertThat(shortScope.exactFallback()).isTrue();
        assertThat(shortScope.candidates()).hasSize(3).allMatch(hit -> hit.version() == 2);
        var exactScope = retriever.search(new SearchRequest("keyword", paper, 2, SearchRequest.Mode.HYBRID));
        assertThat(shortScope.candidates()).isEqualTo(exactScope.candidates());
        var allPapers = retriever.search(new SearchRequest("keyword", null, null,
                SearchRequest.Mode.HYBRID, SearchRequest.Index.HNSW));
        assertThat(allPapers.candidates()).noneMatch(hit -> paper.equals(hit.paperId()) && hit.version() == 1);
    }
}
