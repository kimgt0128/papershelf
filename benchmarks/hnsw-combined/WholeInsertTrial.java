import com.github.jelmerk.hnswlib.core.DistanceFunctions;
import com.github.jelmerk.hnswlib.core.hnsw.HnswIndex;
import java.io.ByteArrayInputStream;
import java.lang.reflect.Field;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.Comparator;
import java.util.List;
import java.util.Locale;
import java.util.Random;
import java.util.concurrent.atomic.AtomicReferenceArray;
import org.eclipse.collections.api.list.primitive.MutableIntList;

/** The same driver times addAll on each classpath. All graph and quality checks are outside the timer. */
public class WholeInsertTrial {
    private static final int K = 10;

    public static void main(String[] args) throws Exception {
        if (Runtime.version().feature() != 21) throw new IllegalArgumentException("Run with Java 21");
        if (args.length != 6) throw new IllegalArgumentException("vectors updates workers paper|shuffled|presplit warmups repeats");
        var corpus = HnswBenchmark.readCorpus(Path.of(args[0]));
        if (!args[3].equals("presplit")) Collections.shuffle(corpus, new Random(8401));
        int count = Integer.parseInt(args[1]);
        int workers = Integer.parseInt(args[2]);
        int warmups = Integer.parseInt(args[4]);
        int repeats = Integer.parseInt(args[5]);
        int baseSize = corpus.size() - 64 - count;
        if (baseSize < K || count < 1 || workers < 1 || warmups < 1 || repeats < 1)
            throw new IllegalArgumentException("Need a base, incremental updates, workers, warmup and measured runs");
        var base = corpus.subList(0, baseSize);
        var updates = new ArrayList<>(corpus.subList(baseSize, baseSize + count));
        var queries = corpus.subList(baseSize + count, corpus.size());
        switch (args[3]) {
            case "paper" -> updates.sort(Comparator.comparing((HnswBenchmark.Vector v) -> v.id().split(":")[0])
                    .thenComparingInt(v -> Integer.parseInt(v.id().split(":")[1]))
                    .thenComparingInt(v -> Integer.parseInt(v.id().split(":")[2])));
            case "shuffled", "presplit" -> { }
            default -> throw new IllegalArgumentException("Unknown update order");
        }
        byte[] snapshot = HnswBenchmark.seed(base, baseSize + count);
        if (System.getProperty("hnsw.base.write") != null) return;
        float[] cutoffs = HnswBenchmark.exactCutoffs(queries, corpus.subList(0, baseSize + count));
        System.out.println("rep,workers,base,updates,insert_ms,vectors_per_s,recall_at_10,new_self_probes,"
                + "new_self_hits,reachable_l0,reachable_new_l0,l0_edges,reciprocal_l0_edges");
        for (int rep = 1-warmups; rep <= repeats; rep++) {
            HnswIndex<String,float[],HnswBenchmark.Vector,Float> index = HnswIndex.load(new ByteArrayInputStream(snapshot));
            long start = System.nanoTime();
            index.addAll(updates, workers, (done, total) -> {}, count);
            long elapsed = System.nanoTime() - start;
            if (index.size() != baseSize + count) throw new IllegalStateException("Wrong node count");
            for (var update : updates)
                if (!Arrays.equals(index.get(update.id()).orElseThrow().vector(), update.vector()))
                    throw new IllegalStateException("Incorrect update contents for " + update.id());
            int hits = 0;
            for (int i = 0; i < queries.size(); i++) {
                var results = index.findNearest(queries.get(i).vector(), K);
                if (results.size() != K || results.stream().map(r -> r.item().id()).distinct().count() != K)
                    throw new IllegalStateException("Query returned missing or duplicate IDs");
                for (var result : results) if (result.distance() <= cutoffs[i]) hits++;
            }
            // Ties among duplicate text embeddings are valid; tolerate roundoff at cosine distance zero.
            int probes = Math.min(count, 64);
            int selfHits = 0;
            for (int i = 0; i < probes; i++) {
                float[] vector = updates.get(i * count / probes).vector();
                float selfDistance = DistanceFunctions.FLOAT_COSINE_DISTANCE.distance(vector, vector);
                var result = index.findNearest(vector, 1);
                if (!result.isEmpty() && result.getFirst().distance() <= selfDistance + 1e-6f) selfHits++;
            }
            var graph = inspect(index, baseSize);
            if (rep > 0) System.out.printf(Locale.ROOT, "%d,%d,%d,%d,%.4f,%.3f,%.8f,%d,%d,%d,%d,%d,%d%n",
                    rep, workers, baseSize, count, elapsed / 1e6, count * 1e9 / elapsed,
                    (double) hits / (K * queries.size()), probes, selfHits,
                    graph.reachable, graph.reachableNew, graph.edges, graph.reciprocal);
        }
    }

    private record GraphStats(int reachable, int reachableNew, int edges, int reciprocal) {}

    private static Field field(Class<?> type, String name) throws ReflectiveOperationException {
        Field value = type.getDeclaredField(name);
        value.setAccessible(true);
        return value;
    }

    // The library exposes no public edge iterator. This verifier is pinned to jelmerk 1.2.1.
    private static GraphStats inspect(HnswIndex<?,?,?,?> index, int baseSize) throws ReflectiveOperationException {
        var nodes = (AtomicReferenceArray<?>) field(HnswIndex.class, "nodes").get(index);
        var entry = field(HnswIndex.class, "entryPoint").get(index);
        Field id = field(entry.getClass(), "id");
        Field connections = field(entry.getClass(), "connections");
        int n = index.size();
        var lists = new MutableIntList[n][];
        for (int i = 0; i < n; i++) {
            var node = nodes.get(i);
            if (node == null || id.getInt(node) != i) throw new IllegalStateException("Invalid internal node");
            lists[i] = (MutableIntList[]) connections.get(node);
        }
        int[] lastSeen = new int[n];
        int tag = 0, edges = 0, reciprocal = 0;
        for (int i = 0; i < n; i++) {
            for (int layer = 0; layer < lists[i].length; layer++) {
                var list = lists[i][layer];
                tag++;
                int cap = layer == 0 ? 2 * index.getM() : index.getM();
                if (list.size() > cap) throw new IllegalStateException("Node degree above cap");
                for (int j = 0; j < list.size(); j++) {
                    int target = list.get(j);
                    if (target < 0 || target >= n || target == i || lists[target].length <= layer
                            || lastSeen[target] == tag) throw new IllegalStateException("Invalid edge " + i + " -> " + target);
                    lastSeen[target] = tag;
                    if (layer == 0) {
                        edges++;
                        if (lists[target][0].contains(i)) reciprocal++;
                    }
                }
            }
        }
        // Pruning can leave asymmetric or unreachable nodes even upstream; record both measures.
        int[] queue = new int[n];
        boolean[] seen = new boolean[n];
        int startId = id.getInt(entry), tail = 1, reachedNew = 0;
        queue[0] = startId; seen[startId] = true;
        for (int head = 0; head < tail; head++) {
            int current = queue[head];
            if (current >= baseSize) reachedNew++;
            for (int i = 0; i < lists[current][0].size(); i++) {
                int neighbor = lists[current][0].get(i);
                if (!seen[neighbor]) {
                    seen[neighbor] = true;
                    queue[tail++] = neighbor;
                }
            }
        }
        return new GraphStats(tail, reachedNew, edges, reciprocal);
    }
}
