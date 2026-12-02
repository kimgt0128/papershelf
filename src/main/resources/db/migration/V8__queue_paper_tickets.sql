ALTER TABLE ingest_jobs ADD COLUMN remaining_tickets integer CHECK (remaining_tickets >= 0);

CREATE TABLE ingest_paper_tickets (
    ticket_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    job_id uuid NOT NULL REFERENCES ingest_jobs(job_id) ON DELETE CASCADE,
    paper_key text NOT NULL,
    status text NOT NULL DEFAULT 'QUEUED',
    token uuid,
    lease_until timestamptz,
    failed_stage text,
    UNIQUE (job_id, paper_key)
);

CREATE INDEX ingest_pending_tickets ON ingest_paper_tickets (ticket_id)
    WHERE status IN ('QUEUED', 'PROCESSING');
CREATE INDEX ingest_pending_manifests ON ingest_jobs (created_at, job_id)
    WHERE remaining_tickets IS NULL AND status IN ('QUEUED', 'PROCESSING');
