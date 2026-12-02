package io.github.kimgt0128.papershelf.index;

import java.io.*;
import java.nio.charset.StandardCharsets;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.List;
import org.springframework.ai.transformers.TransformersEmbeddingModel;

/** Bind each scheduled poller to its own child even when the scheduler changes Java threads. */
public class ProcessFarm extends TransformersEmbeddingModel {
    private static final ThreadLocal<Integer> SLOT = new ThreadLocal<>();
    private final int workers;
    private final Path modelDir;
    private final List<Child> children = new ArrayList<>();

    public ProcessFarm(int workers, Path modelDir) {
        this.workers = workers;
        this.modelDir = modelDir;
    }

    public static void runPoll(int slot, Runnable poll) {
        SLOT.set(slot);
        try { poll.run(); } finally { SLOT.remove(); }
    }

    @Override
    public void afterPropertiesSet() throws Exception {
        try {
            for (int i = 0; i < workers; i++) {
                var process = new ProcessBuilder(Path.of(System.getProperty("java.home"), "bin/java").toString(),
                        "-Xms64m", "-Xmx512m", "-cp", System.getenv("MINILM_BENCH_CHILD_CLASSPATH"),
                        ModelChild.class.getName(), modelDir.toString())
                        .redirectError(ProcessBuilder.Redirect.INHERIT).start();
                children.add(new Child(process));
            }
            for (int i = 0; i < workers; i++) {
                var child = children.get(i);
                if (child.from.readInt() != 384) throw new IOException("Invalid child startup handshake");
                System.err.printf("MINILM_READY slot=%d pid=%d%n", i, child.process.pid());
            }
        } catch (Exception failure) {
            close();
            throw failure;
        }
    }

    @Override
    public List<float[]> embed(List<String> texts) {
        var slot = SLOT.get();
        return children.get(slot == null ? 0 : slot).embed(texts);
    }

    @Override
    public void close() {
        for (var child : children) child.process.destroy();
    }

    private static class Child {
        final Process process;
        final DataOutputStream to;
        final DataInputStream from;
        Child(Process process) {
            this.process = process;
            to = new DataOutputStream(new BufferedOutputStream(process.getOutputStream()));
            from = new DataInputStream(new BufferedInputStream(process.getInputStream()));
        }

        synchronized List<float[]> embed(List<String> texts) {
            try {
                to.writeInt(texts.size());
                for (var text : texts) {
                    byte[] bytes = text.getBytes(StandardCharsets.UTF_8);
                    to.writeInt(bytes.length);
                    to.write(bytes);
                }
                to.flush();
                if (from.readInt() != texts.size()) throw new IOException("Invalid reply from model");
                var output = new ArrayList<float[]>(texts.size());
                for (int i = 0; i < texts.size(); i++) {
                    float[] vector = new float[384];
                    for (int j = 0; j < vector.length; j++) vector[j] = from.readFloat();
                    output.add(vector);
                }
                return output;
            } catch (IOException failure) {
                throw new UncheckedIOException("Model process " + process.pid() + " failed", failure);
            }
        }
    }
}
