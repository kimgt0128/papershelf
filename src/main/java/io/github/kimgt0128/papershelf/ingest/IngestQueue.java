package io.github.kimgt0128.papershelf.ingest;

import java.io.IOException;
import java.util.Collection;
import java.util.List;
import java.util.Optional;
import java.util.UUID;

import io.github.kimgt0128.papershelf.corpus.CorpusManifest;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.core.simple.JdbcClient;
import org.springframework.stereotype.Repository;
import org.springframework.transaction.annotation.Transactional;

@Repository
public class IngestQueue {
    public record Claim(long ticketId, UUID jobId, String shardId, String paperKey, UUID token) {}
    private record ManifestJob(UUID jobId, String shardId) {}
    private static final String READY_TICKET = """
            (status='QUEUED' OR (status='PROCESSING' AND lease_until <= now()))
            """;
    private static final String READY_MANIFEST = "remaining_tickets IS NULL AND " + READY_TICKET;
    private final JdbcClient jdbc;
    private final JdbcTemplate batches;
    private final CorpusManifest manifest;

    public IngestQueue(JdbcClient jdbc, JdbcTemplate batches, CorpusManifest manifest) {
        this.jdbc = jdbc;
        this.batches = batches;
        this.manifest = manifest;
    }

    @Transactional
    public Optional<Claim> claim() {
        var ticket = claimTicket();
        if (ticket.isPresent()) return ticket;
        var job = jdbc.sql("SELECT job_id, shard_id FROM ingest_jobs WHERE " + READY_MANIFEST
                        + " ORDER BY created_at, job_id LIMIT 1 FOR UPDATE SKIP LOCKED")
                .query(ManifestJob.class).optional();
        if (job.isEmpty()) return Optional.empty();
        return expand(job.get()) ? claimTicket() : Optional.empty();
    }

    private boolean expand(ManifestJob job) {
        List<String> keys;
        try {
            keys = manifest.paperKeys(job.shardId());
        } catch (IOException | IllegalArgumentException invalid) {
            jdbc.sql("UPDATE ingest_jobs SET status='FAILED', failed_stage='manifest', token=NULL, lease_until=NULL WHERE job_id=?")
                    .param(job.jobId()).update();
            return false;
        }
        batches.batchUpdate("INSERT INTO ingest_paper_tickets (job_id, paper_key) VALUES (?, ?)",
                keys, 256, (statement, key) -> {
                    statement.setObject(1, job.jobId());
                    statement.setString(2, key);
                });
        jdbc.sql("UPDATE ingest_jobs SET status='PROCESSING', remaining_tickets=?, token=NULL, lease_until=NULL WHERE job_id=?")
                .params(keys.size(), job.jobId()).update();
        return true;
    }

    private Optional<Claim> claimTicket() {
        return jdbc.sql("""
                WITH next AS (
                    SELECT ticket_id FROM ingest_paper_tickets WHERE %s
                    ORDER BY ticket_id LIMIT 1 FOR UPDATE SKIP LOCKED
                )
                UPDATE ingest_paper_tickets t SET status='PROCESSING', token=?, lease_until=now()+interval '5 minutes'
                FROM next, ingest_jobs j WHERE t.ticket_id=next.ticket_id AND j.job_id=t.job_id
                RETURNING t.ticket_id, t.job_id, j.shard_id, t.paper_key, t.token
                """.formatted(READY_TICKET)).param(UUID.randomUUID()).query(Claim.class).optional();
    }

    public boolean allReadyWorkIsLocked() {
        return jdbc.sql("""
                SELECT (EXISTS(SELECT 1 FROM ingest_paper_tickets WHERE %1$s)
                     OR EXISTS(SELECT 1 FROM ingest_jobs WHERE %2$s))
                   AND NOT EXISTS(SELECT 1 FROM ingest_paper_tickets WHERE %1$s LIMIT 1 FOR UPDATE SKIP LOCKED)
                   AND NOT EXISTS(SELECT 1 FROM ingest_jobs WHERE %2$s LIMIT 1 FOR UPDATE SKIP LOCKED)
                """.formatted(READY_TICKET, READY_MANIFEST)).query(Boolean.class).single();
    }

    public int renewActive(Collection<Claim> active) {
        var leases = active.stream().map(claim -> new Object[]{claim.ticketId(), claim.token()}).toList();
        if (leases.isEmpty()) return 0;
        return jdbc.sql("""
                UPDATE ingest_paper_tickets SET lease_until=now()+interval '5 minutes'
                WHERE (ticket_id, token) IN (:leases)
                """).param("leases", leases).update();
    }

    public void finish(Claim c, String failedStage) {
        jdbc.sql("""
                WITH finished AS (
                    UPDATE ingest_paper_tickets SET status=:status, failed_stage=:stage, token=NULL, lease_until=NULL
                    WHERE ticket_id=:id AND token=:token RETURNING job_id
                )
                UPDATE ingest_jobs j SET remaining_tickets=j.remaining_tickets-1,
                    failed_stage=coalesce(j.failed_stage, :stage),
                    status=CASE WHEN j.remaining_tickets>1 THEN 'PROCESSING'
                                WHEN coalesce(j.failed_stage, :stage) IS NULL THEN 'COMPLETED' ELSE 'FAILED' END
                FROM finished WHERE j.job_id=finished.job_id
                """).param("status", failedStage == null ? "COMPLETED" : "FAILED")
                .param("stage", failedStage, java.sql.Types.VARCHAR)
                .param("id", c.ticketId()).param("token", c.token()).update();
    }
}
