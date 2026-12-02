import com.github.jelmerk.hnswlib.core.DistanceFunctions;
import com.github.jelmerk.hnswlib.core.Item;
import com.github.jelmerk.hnswlib.core.hnsw.HnswIndex;
import java.io.ByteArrayInputStream;
import java.io.ByteArrayOutputStream;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardOpenOption;
import java.time.Duration;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.HashSet;
import java.util.List;
import java.util.Locale;
import java.util.Random;
import java.util.TreeMap;
import jdk.jfr.Recording;
import jdk.jfr.consumer.RecordingFile;

/** Isolates real JVM-side HNSW index updates from HTML parsing and inference. */
public final class HnswBenchmark {
    private static final int K = 10;
    private static final int M = 16;
    private static final int EF_CONSTRUCTION = 96;
    private static final int EF_SEARCH = 64;
    private static final int SEED = 8401;

    record Vector(String id, float[] vector) implements Item<String, float[]> {
        public int dimensions() { return vector.length; }
    }

    public static void main(String[] args) throws Exception {
        if (args.length < 1 || args.length > 4) {
            throw new IllegalArgumentException("Usage: benchmarkHnsw <vectors.tsv> [repeats] [workers-csv] [updates]");
        }
        int repeats = args.length > 1 ? Integer.parseInt(args[1]) : 3;
        int[] workers = Arrays.stream((args.length > 2 ? args[2] : "1,2,4").split(","))
                .mapToInt(Integer::parseInt).toArray();
        if (repeats <= 0 || Arrays.stream(workers).anyMatch(w -> w <= 0)) {
            throw new IllegalArgumentException("Repeats and workers must be positive");
        }
        var corpus = readCorpus(Path.of(args[0]));
        Collections.shuffle(corpus, new Random(SEED));
        int n = corpus.size();
        int queryCount = Math.min(64, Math.max(1, n / 10));
        int updateCount = args.length == 4 ? Integer.parseInt(args[3]) : n / 5;
        int baseCount = n - queryCount - updateCount;
        if (updateCount <= 0 || baseCount < K) {
            throw new IllegalArgumentException("Update count must leave a base graph of at least " + K + " items");
        }
        var base = corpus.subList(0, baseCount);
        var updates = corpus.subList(baseCount, n - queryCount);
        var queries = corpus.subList(n - queryCount, n);
        var snapshot = seed(base, baseCount + updates.size());
        float[] limits = exactCutoffs(queries, corpus.subList(0, n - queryCount));

        var recording = System.getProperty("hnsw.jfr");
        if (recording != null && (workers.length != 1 || repeats != 1)) {
            throw new IllegalArgumentException("JFR diagnostics require one worker setting and one measured repeat");
        }
        System.out.println("rep,workers,dimensions,base,updates,queries,insert_ms,vectors_per_s,recall_at_10,query_p95_us");
        for (int round = -1; round < repeats; round++) {
            for (int i = 0; i < workers.length; i++) {
                int w = workers[(Math.max(0, round) + i) % workers.length];
                HnswIndex<String, float[], Vector, Float> index = HnswIndex.load(new ByteArrayInputStream(snapshot));
                boolean profile = recording != null && round == 0;
                try (Recording rec = profile ? startRecording() : null) {
                    long start = System.nanoTime();
                    index.addAll(updates, w, (done, total) -> {}, updates.size());
                    long elapsed = System.nanoTime() - start;
                    if (profile) {
                        rec.stop();
                        rec.dump(Path.of(recording));
                    }
                    if (index.size() != n - queryCount) throw new IllegalStateException("Missing indexed items");
                    int hits = 0;
                    long[] latency = new long[queryCount];
                    for (int q = 0; q < queries.size(); q++) {
                        start = System.nanoTime();
                        var result = index.findNearest(queries.get(q).vector(), K);
                        latency[q] = System.nanoTime() - start;
                        if (result.size() != K || result.stream().map(r -> r.item().id()).distinct().count() != K) {
                            throw new IllegalStateException("Expected ten distinct neighbours");
                        }
                        for (var neighbor : result) if (neighbor.distance() <= limits[q]) hits++;
                    }
                    Arrays.sort(latency);
                    if (round >= 0) {
                        System.out.printf(Locale.ROOT, "%d,%d,%d,%d,%d,%d,%.3f,%.2f,%.5f,%.2f%n",
                                round + 1, w, base.getFirst().dimensions(), base.size(), updates.size(), queryCount,
                                elapsed / 1e6, updates.size() * 1e9 / elapsed, (double) hits / (K * queryCount),
                                latency[(int) Math.ceil(0.95 * queryCount) - 1] / 1e3);
                    }
                }
                if (profile) reportBlockedNodeEnters(Path.of(recording));
            }
        }
    }

    static byte[] seed(List<Vector> base, int capacity) throws Exception {
        // The fork comparison runner owns these files. Only read locally generated, trusted snapshots.
        String readPath = System.getProperty("hnsw.base.read");
        String writePath = System.getProperty("hnsw.base.write");
        if (readPath != null && writePath != null) throw new IllegalArgumentException("Choose one snapshot mode");
        if (readPath != null) {
            byte[] bytes = Files.readAllBytes(Path.of(readPath));
            HnswIndex<String, float[], Vector, Float> saved = HnswIndex.load(new ByteArrayInputStream(bytes));
            if (saved.getMaxItemCount() != capacity || saved.size() != base.size()
                    || saved.getDimensions() != base.getFirst().dimensions() || saved.getM() != M
                    || saved.getEf() != EF_SEARCH || saved.getEfConstruction() != EF_CONSTRUCTION) {
                throw new IllegalArgumentException("Snapshot settings or base size mismatch");
            }
            for (var row : base) {
                var item = saved.get(row.id()).orElseThrow(() -> new IllegalArgumentException("Missing base " + row.id()));
                if (!Arrays.equals(item.vector(), row.vector())) throw new IllegalArgumentException("Changed base " + row.id());
            }
            return bytes;
        }
        HnswIndex<String, float[], Vector, Float> index = HnswIndex
                .newBuilder(base.getFirst().dimensions(), DistanceFunctions.FLOAT_COSINE_DISTANCE, capacity)
                .withM(M).withEfConstruction(EF_CONSTRUCTION).withEf(EF_SEARCH).build();
        for (var item : base) index.add(item);
        var buffer = new ByteArrayOutputStream();
        index.save(buffer);
        byte[] bytes = buffer.toByteArray();
        if (writePath != null) Files.write(Path.of(writePath), bytes, StandardOpenOption.CREATE_NEW);
        return bytes;
    }

    static ArrayList<Vector> readCorpus(Path path) throws Exception {
        var vectors = new ArrayList<Vector>();
        var ids = new HashSet<String>();
        try (var reader = Files.newBufferedReader(path)) {
            String line;
            while ((line = reader.readLine()) != null) {
                var pair = line.split("\\t", 2);
                if (pair.length != 2 || pair[0].isBlank() || !ids.add(pair[0])) {
                    throw new IllegalArgumentException("Missing or duplicate ID at row " + (vectors.size() + 1));
                }
                var fields = pair[1].strip().split("\\s+");
                var vector = new float[fields.length];
                double squaredNorm = 0;
                for (int d = 0; d < vector.length; d++) {
                    vector[d] = Float.parseFloat(fields[d]);
                    squaredNorm += (double) vector[d] * vector[d];
                }
                if (!Double.isFinite(squaredNorm) || squaredNorm == 0 ||
                        (!vectors.isEmpty() && vector.length != vectors.getFirst().dimensions())) {
                    throw new IllegalArgumentException("Invalid vector " + pair[0]);
                }
                vectors.add(new Vector(pair[0], vector));
            }
        }
        if (vectors.size() < 20) throw new IllegalArgumentException("Need at least 20 distinct chunks");
        return vectors;
    }

    // All candidates tied at the exact kth distance are interchangeable in recall scoring.
    static float[] exactCutoffs(List<Vector> queries, List<Vector> indexed) {
        var cutoffs = new float[queries.size()];
        var distances = new float[indexed.size()];
        for (int q = 0; q < queries.size(); q++) {
            for (int i = 0; i < indexed.size(); i++) {
                distances[i] = DistanceFunctions.FLOAT_COSINE_DISTANCE.distance(queries.get(q).vector(), indexed.get(i).vector());
            }
            Arrays.sort(distances);
            cutoffs[q] = distances[K - 1];
        }
        return cutoffs;
    }

    private static Recording startRecording() {
        var rec = new Recording();
        rec.enable("jdk.JavaMonitorEnter").withThreshold(Duration.ZERO).withStackTrace();
        rec.start();
        return rec;
    }

    private static void reportBlockedNodeEnters(Path path) throws Exception {
        long count = 0;
        long nanos = 0;
        var sites = new TreeMap<String, Long>();
        try (var file = new RecordingFile(path)) {
            while (file.hasMoreEvents()) {
                var event = file.readEvent();
                if (event.getEventType().getName().equals("jdk.JavaMonitorEnter")
                        && event.getThread().getJavaName().startsWith("indexer-")
                        && event.getClass("monitorClass").getName().equals(HnswIndex.class.getName() + "$Node")) {
                    count++;
                    var stack = event.getStackTrace();
                    if (stack != null && !stack.getFrames().isEmpty()) {
                        var frame = stack.getFrames().getFirst();
                        var site = frame.getMethod().getName() + ":" + frame.getLineNumber();
                        sites.merge(site, 1L, Long::sum);
                    }
                    nanos += event.getDuration().toNanos();
                }
            }
        }
        System.err.printf(Locale.ROOT, "JFR HnswIndex$Node blocked enters=%d, cumulative wait=%.3fms%n", count, nanos / 1e6);
        sites.forEach((site, events) -> System.err.printf("JFR node entry site=%s events=%d%n", site, events));
    }
}
