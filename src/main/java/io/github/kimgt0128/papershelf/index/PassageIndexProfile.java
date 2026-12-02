package io.github.kimgt0128.papershelf.index;

import java.io.IOException;
import java.io.OutputStream;
import java.nio.file.Files;
import java.nio.file.Path;
import java.security.DigestInputStream;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.HexFormat;
import org.springframework.ai.embedding.EmbeddingModel;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.boot.sql.init.dependency.DependsOnDatabaseInitialization;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Component;

/** Bind reads and writes to the model, tokenizer and chunk layout that produced this DB. */
@Component
@DependsOnDatabaseInitialization
public class PassageIndexProfile {
    public PassageIndexProfile(JdbcTemplate jdbc, SectionAwareChunker chunker, EmbeddingModel model,
            @Value("${papershelf.model-dir:models/minilm}") Path modelDir,
            @Value("${papershelf.embedding-dimensions:384}") int dimensions) throws IOException, NoSuchAlgorithmException {
        var columnSize = jdbc.queryForObject("""
                SELECT atttypmod FROM pg_attribute
                WHERE attrelid='passages'::regclass AND attname='embedding'
                """, Integer.class);
        if (columnSize == null || columnSize != dimensions || model.embed("dimension check").length != dimensions) {
            throw new IllegalStateException("Embedding model, configured dimensions and passages column must agree");
        }
        String profile = dimensions + "/" + chunker.profile() + "/"
                + sha256(modelDir.resolve("model.onnx")) + "/" + sha256(modelDir.resolve("tokenizer.json"));
        jdbc.update("INSERT INTO passage_index_profile VALUES (true, ?) ON CONFLICT DO NOTHING", profile);
        if (!profile.equals(jdbc.queryForObject("SELECT profile FROM passage_index_profile WHERE singleton", String.class))) {
            throw new IllegalStateException("The search index has a different embedding/chunk profile. Use a new database and reindex.");
        }
    }

    private static String sha256(Path file) throws IOException, NoSuchAlgorithmException {
        var digest = MessageDigest.getInstance("SHA-256");
        try (var stream = new DigestInputStream(Files.newInputStream(file), digest)) {
            stream.transferTo(OutputStream.nullOutputStream());
        }
        return HexFormat.of().formatHex(digest.digest());
    }
}
