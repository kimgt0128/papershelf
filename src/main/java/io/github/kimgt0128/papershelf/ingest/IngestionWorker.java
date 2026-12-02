package io.github.kimgt0128.papershelf.ingest;

import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.security.MessageDigest;
import java.util.HexFormat;
import java.util.Optional;
import java.util.Set;
import java.util.concurrent.ConcurrentHashMap;

import io.github.kimgt0128.papershelf.corpus.CorpusManifest;
import io.github.kimgt0128.papershelf.index.PassageVectorWriter;
import io.github.kimgt0128.papershelf.index.PaperHtmlParser;
import io.github.kimgt0128.papershelf.index.PaperParagraphStore;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.dao.PessimisticLockingFailureException;
import org.springframework.stereotype.Component;

@Component
public class IngestionWorker {
    private static final Logger log = LoggerFactory.getLogger(IngestionWorker.class);
    private final IngestQueue queue;
    private final CorpusManifest manifest;
    private final PaperHtmlParser parser;
    private final PaperParagraphStore store;
    private final PassageVectorWriter vectors;
    private final Set<IngestQueue.Claim> active = ConcurrentHashMap.newKeySet();

    public IngestionWorker(IngestQueue queue, CorpusManifest manifest, PaperHtmlParser parser, PaperParagraphStore store,
            PassageVectorWriter vectors) {
        this.vectors = vectors;
        this.queue = queue;
        this.manifest = manifest;
        this.parser = parser;
        this.store = store;
    }

    public enum Poll { PROCESSED, IDLE, CONTENDED }

    public Poll runOnce() {
        Optional<IngestQueue.Claim> next;
        try {
            next = queue.claim();
            if (next.isEmpty()) return queue.allReadyWorkIsLocked() ? Poll.CONTENDED : Poll.IDLE;
        } catch (PessimisticLockingFailureException contention) {
            return Poll.CONTENDED;
        }
        var claim = next.get();
        active.add(claim);
        try {
            process(claim);
        } finally {
            active.remove(claim);
        }
        return Poll.PROCESSED;
    }

    void renewActiveLeases() {
        queue.renewActive(active);
    }

    private void process(IngestQueue.Claim claim) {
        String stage = "manifest";
        try {
            var paper = manifest.paper(claim.shardId(), claim.paperKey());
            stage = "read";
            byte[] bytes = Files.readAllBytes(paper.html());
            String hash = HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256").digest(bytes));
            stage = "parse";
            var paragraphs = parser.parse(new String(bytes, StandardCharsets.UTF_8), paper.source());
            stage = "store";
            store.save(paper.id(), paper.version(), hash, paragraphs);
            stage = "index";
            vectors.index(paper.id(), paper.version(), paragraphs);
        } catch (Exception failure) {
            log.atWarn().addKeyValue("job_id", claim.jobId()).addKeyValue("ticket_id", claim.ticketId())
                    .addKeyValue("paper_key", claim.paperKey()).addKeyValue("stage", stage)
                    .addKeyValue("error_type", failure.getClass().getSimpleName()).log("job.failed");
            queue.finish(claim, stage);
            return;
        }
        queue.finish(claim, null);
    }
}
