package io.github.kimgt0128.papershelf.ingest;

import io.github.kimgt0128.papershelf.index.PaperParagraph;
import io.github.kimgt0128.papershelf.index.PaperParagraphStore;
import io.github.kimgt0128.papershelf.index.PassageVectorWriter;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.List;
import java.util.UUID;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;

import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.boot.webmvc.test.autoconfigure.AutoConfigureMockMvc;
import org.springframework.dao.DataIntegrityViolationException;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.test.context.DynamicPropertyRegistry;
import org.springframework.test.context.DynamicPropertySource;
import org.springframework.test.web.servlet.MockMvc;
import org.springframework.transaction.annotation.Propagation;
import org.springframework.transaction.annotation.Transactional;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.post;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.*;

@SpringBootTest(properties = {"papershelf.worker-enabled=false", "papershelf.embedding-batch-size=1"})
@AutoConfigureMockMvc
@Transactional
class IngestionWorkerTest {
    @TempDir static Path corpus;
    @DynamicPropertySource
    static void corpusRoot(DynamicPropertyRegistry registry) {
        registry.add("papershelf.corpus-root", () -> corpus.toString());
    }

    @Autowired IngestJobStore jobs;
    @Autowired IngestionWorker worker;
    @Autowired IngestQueue queue;
    @Autowired JdbcTemplate jdbc;
    @Autowired MockMvc mvc;
    @Autowired PaperParagraphStore paragraphs;
    @Autowired PassageVectorWriter vectors;

    private IngestJob enqueue(String shard) {
        var job = jobs.submit(new SubmitIngestRequest(UUID.randomUUID(), shard));
        jdbc.update("UPDATE ingest_jobs SET created_at='-infinity' WHERE job_id=?", job.jobId());
        return job;
    }

    @Test
    void ingestsTheManifestAndServesItsVersionedParagraph() throws Exception {
        var shard = Files.createDirectories(corpus.resolve("worker-test"));
        Files.writeString(shard.resolve("manifest.txt"), "1234.56789v1");
        Files.writeString(shard.resolve("1234.56789v1.html"),
                "<article><section id='S1'><h2>Evaluation</h2><p>Ten trials.</p></section></article>");
        var job = enqueue("worker-test");
        worker.runOnce();
        mvc.perform(get("/jobs/" + job.jobId())).andExpect(jsonPath("$.status").value("COMPLETED"));
        mvc.perform(get("/papers/1234.56789/versions/1/paragraphs/1")).andExpect(status().isOk())
                .andExpect(jsonPath("$.sourceUri").value("https://arxiv.org/html/1234.56789v1#S1"))
                .andExpect(jsonPath("$.text").value("Ten trials."));
    }

    @Test
    void retrievesTheRequestedVersionAndItsParent() throws Exception {
        var shard = Files.createDirectories(corpus.resolve("search-test"));
        Files.writeString(shard.resolve("manifest.txt"), "2401.12345v1\n2401.12345v2");
        for (int version = 1; version <= 2; version++) {
            Files.writeString(shard.resolve("2401.12345v" + version + ".html"),
                    "<article><section id='S1'><p>MPI_Allreduce benchmark version " + version + ".</p></section></article>");
        }
        enqueue("search-test");
        worker.runOnce();
        worker.runOnce();
        for (String mode : java.util.List.of("VECTOR", "HYBRID")) {
            mvc.perform(post("/search").contentType("application/json").content("""
                    {"question":"MPI_Allreduce","paperId":"2401.12345","version":1,"mode":"%s"}
                    """.formatted(mode))).andExpect(status().isOk())
                    .andExpect(jsonPath("$.hits[0].version").value(1))
                    .andExpect(jsonPath("$.hits[0].paragraph").value("MPI_Allreduce benchmark version 1."))
                    .andExpect(jsonPath("$.candidates[0].sourceUri").value("https://arxiv.org/html/2401.12345v1#S1"));
        }
        mvc.perform(post("/search").contentType("application/json").content("""
                {"question":"MPI_Allreduce","mode":"HYBRID"}
                """)).andExpect(status().isOk()).andExpect(jsonPath("$.hits[0].version").value(2));
        mvc.perform(post("/search").contentType("application/json").content("""
                {"question":"MPI_Allreduce","paperId":"2401.12345"}
                """)).andExpect(status().isBadRequest());
    }

    @Test
    void exposesTheFailureStageForAnUnknownShard() {
        var job = enqueue("no-such-shard");
        worker.runOnce();
        var failed = jobs.find(job.jobId()).orElseThrow();
        assertThat(failed.status()).isEqualTo("FAILED");
        assertThat(failed.failedStage()).isEqualTo("manifest");
    }

    @Test
    void anExpiredClaimCannotOverwriteTheRecoveredJob() throws Exception {
        var shard = Files.createDirectories(corpus.resolve("recovery"));
        Files.writeString(shard.resolve("manifest.txt"), "1234.56789v1");
        var job = enqueue("recovery");
        jdbc.update("UPDATE ingest_jobs SET status='PROCESSING', token=?, lease_until='-infinity' WHERE job_id=?",
                UUID.randomUUID(), job.jobId());
        var old = queue.claim().orElseThrow();
        jdbc.update("UPDATE ingest_paper_tickets SET lease_until='-infinity' WHERE ticket_id=?", old.ticketId());
        var recovered = queue.claim().orElseThrow();
        assertThat(recovered.ticketId()).isEqualTo(old.ticketId());
        assertThat(recovered.token()).isNotEqualTo(old.token());
        assertThat(queue.renewActive(List.of(old))).isZero();
        assertThat(queue.renewActive(List.of(old, recovered))).isEqualTo(1);
        queue.finish(recovered, null);
        queue.finish(old, "read");
        assertThat(jobs.find(job.jobId()).orElseThrow().status()).isEqualTo("COMPLETED");
    }

    @Test
    @Transactional(propagation = Propagation.NOT_SUPPORTED)
    void workersClaimSeparatePapersAndFinishOneParentEvenIfATicketFails() throws Exception {
        var shard = Files.createDirectories(corpus.resolve("tickets"));
        Files.writeString(shard.resolve("manifest.txt"), "1234.56789v1\n1234.56789v2\n1234.56789v2\n1234.56789v3");
        var job = enqueue("tickets");
        try {
            var first = queue.claim().orElseThrow();
            assertThat(first.paperKey()).isEqualTo("1234.56789v1");
            assertThat(jobs.submit(new SubmitIngestRequest(job.runId(), "tickets")).jobId()).isEqualTo(job.jobId());
            IngestQueue.Claim third;
            try (var connection = jdbc.getDataSource().getConnection()) {
                connection.setAutoCommit(false);
                try (var lock = connection.prepareStatement(
                        "SELECT ticket_id FROM ingest_paper_tickets WHERE job_id=? AND paper_key=? FOR UPDATE")) {
                    lock.setObject(1, job.jobId());
                    lock.setString(2, "1234.56789v2");
                    lock.executeQuery().close();
                    third = queue.claim().orElseThrow();
                    assertThat(third.paperKey()).isEqualTo("1234.56789v3");
                    assertThat(worker.runOnce()).isEqualTo(IngestionWorker.Poll.CONTENDED);
                } finally {
                    connection.rollback();
                }
            }
            var second = queue.claim().orElseThrow();
            assertThat(second.paperKey()).isEqualTo("1234.56789v2");
            assertThat(worker.runOnce()).isEqualTo(IngestionWorker.Poll.IDLE);
            queue.finish(first, "read");
            queue.finish(first, null);
            var partial = jobs.find(job.jobId()).orElseThrow();
            assertThat(partial.status()).isEqualTo("PROCESSING");
            assertThat(partial.failedStage()).isNull();
            var start = new CountDownLatch(1);
            try (var pool = Executors.newFixedThreadPool(2)) {
                var finished = List.of(second, third).stream().map(ticket -> pool.submit(() -> {
                    start.await();
                    queue.finish(ticket, null);
                    return ticket.ticketId();
                })).toList();
                start.countDown();
                for (var result : finished) result.get(5, TimeUnit.SECONDS);
            }
            var failed = jobs.find(job.jobId()).orElseThrow();
            assertThat(failed.status()).isEqualTo("FAILED");
            assertThat(failed.failedStage()).isEqualTo("read");
            assertThat(jdbc.queryForObject("SELECT remaining_tickets FROM ingest_jobs WHERE job_id=?",
                    Integer.class, job.jobId())).isZero();
        } finally {
            jdbc.update("DELETE FROM ingest_jobs WHERE job_id=?", job.jobId());
        }
    }

    @Test
    @Transactional(propagation = Propagation.NOT_SUPPORTED)
    void failedSecondBatchLeavesNoVisiblePassagesAndCanBeRetried() {
        String paper = "test-" + UUID.randomUUID();
        var valid = new PaperParagraph(1, "", "First paragraph.", "urn:test:1");
        var missingParent = new PaperParagraph(2, "", "Second paragraph.", "urn:test:2");
        try {
            paragraphs.save(paper, 1, "test", List.of(valid));
            assertThatThrownBy(() -> vectors.index(paper, 1, List.of(valid, missingParent)))
                    .isInstanceOf(DataIntegrityViolationException.class);
            String count = "SELECT count(*) FROM passages WHERE paper_id=?";
            assertThat(jdbc.queryForObject(count, Integer.class, paper)).isZero();
            vectors.index(paper, 1, List.of(valid));
            vectors.index(paper, 1, List.of(valid));
            assertThat(jdbc.queryForObject(count, Integer.class, paper)).isEqualTo(1);
        } finally {
            jdbc.update("DELETE FROM passages WHERE paper_id=?", paper);
            jdbc.update("DELETE FROM paper_paragraphs WHERE paper_id=?", paper);
            jdbc.update("DELETE FROM paper_versions WHERE paper_id=?", paper);
        }
    }
}
