package io.github.kimgt0128.papershelf.index;

import java.io.*;
import java.nio.charset.StandardCharsets;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.List;

/** Exactly one model in this JVM. Keep diagnostics off the binary response pipe. */
public class ModelChild {
    public static void main(String[] args) throws Exception {
        var replies = new DataOutputStream(new BufferedOutputStream(System.out));
        System.setOut(System.err);
        var input = new DataInputStream(new BufferedInputStream(System.in));
        try (var model = new MiniLmConfiguration().embeddingModel(Path.of(args[0]))) {
            model.afterPropertiesSet();
            if (model.embed("dimension check").length != 384) throw new IOException("Unexpected model dimensions");
            replies.writeInt(384);
            replies.flush();
            while (true) {
                int size;
                try { size = input.readInt(); } catch (EOFException end) { return; }
                if (size < 1 || size > 16) throw new IOException("Invalid batch size " + size);
                List<String> texts = new ArrayList<>(size);
                for (int i = 0; i < size; i++) {
                    int length = input.readInt();
                    if (length < 0 || length > 4_000_000) throw new IOException("Invalid text length");
                    byte[] bytes = new byte[length];
                    input.readFully(bytes);
                    texts.add(new String(bytes, StandardCharsets.UTF_8));
                }
                var vectors = model.embed(texts);
                if (vectors.size() != size) throw new IOException("Model returned incorrect batch size");
                replies.writeInt(size);
                for (var vector : vectors) {
                    if (vector.length != 384) throw new IOException("Model returned incorrect dimensions");
                    for (float value : vector) replies.writeFloat(value);
                }
                replies.flush();
            }
        }
    }
}
