import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Random;
import java.util.concurrent.Callable;
import java.util.concurrent.Executors;
import java.util.concurrent.ThreadPoolExecutor;

/** Controlled benchmark of a single graph layer's reverse-neighbor updates. Uses Java 21. */
public class GraphUpdateBench {
    enum Policy { LOCKED, OPTIMISTIC, GROUPED }
    record Case(int workers, Policy policy) {}
    record Proposal(int target, int[] sources) {}
    record Batch(List<Proposal> edges) {}

    static final class Node {
        // Once published, an array is never modified. Readers can safely reuse its reference.
        volatile int[] neighbors;
        Node(int[] initial) { neighbors = initial; }
    }

    static final class Counts {
        long monitorEntries, enterNanos, holdNanos, retries, publications, scores;
        void add(Counts other) {
            monitorEntries += other.monitorEntries;
            enterNanos += other.enterNanos;
            holdNanos += other.holdNanos;
            retries += other.retries;
            publications += other.publications;
            scores += other.scores;
        }
    }

    final float[][] vectors;
    final int degree;
    final int[][] initial, expected;
    final List<Batch> batches = new ArrayList<>();
    final int baseSize;
    long edgeCount, distinctTargetsByBatch;

    GraphUpdateBench(float[][] vectors, int degree, int baseSize, int batchSize) {
        if (degree < 1 || baseSize <= degree || baseSize >= vectors.length || batchSize < 1)
            throw new IllegalArgumentException("Require 1 <= neighbors < base-size < row count and batch-size >= 1");
        this.vectors = vectors;
        this.degree = degree;
        this.baseSize = baseSize;
        initial = new int[vectors.length][];
        for (int target = 0; target < baseSize; target++)
            initial[target] = nearestInPrefix(target, baseSize);

        // Every policy receives the same proposals, computed from each batch's starting population.
        // New nodes in a batch cannot select other nodes in that batch.
        var incoming = new ArrayList<List<Integer>>();
        for (int i = 0; i < vectors.length; i++) incoming.add(new ArrayList<>());
        for (int start = baseSize; start < vectors.length;) {
            int end = (int) Math.min((long) start + batchSize, vectors.length);
            var edges = new ArrayList<Proposal>();
            var touched = new HashSet<Integer>();
            for (int source = start; source < end; source++) {
                initial[source] = nearestInPrefix(source, start);
                for (int target : initial[source]) {
                    edges.add(new Proposal(target, new int[]{source}));
                    incoming.get(target).add(source);
                    touched.add(target);
                }
            }
            batches.add(new Batch(List.copyOf(edges)));
            edgeCount += edges.size();
            distinctTargetsByBatch += touched.size();
            start = end;
        }
        // Oracle: apply the definition once to each complete candidate set. No worker ordering.
        expected = new int[vectors.length][];
        for (int target = 0; target < vectors.length; target++) {
            expected[target] = select(target, initial[target], ids(incoming.get(target)));
            var unique = new HashSet<Integer>();
            for (int id : expected[target]) {
                if (id == target || id < 0 || id >= vectors.length || !unique.add(id))
                    throw new AssertionError("Invalid neighbor " + id + " for node " + target);
            }
            if (expected[target].length != degree) throw new AssertionError("Unexpected node degree");
        }
    }

    static int[] ids(List<Integer> values) {
        return values.stream().mapToInt(Integer::intValue).toArray();
    }

    long scoreKey(int a, int b) {
        double dot = 0;
        for (int i = 0; i < vectors[a].length; i++) dot += (double) vectors[a][i] * vectors[b][i];
        float distance = (float) Math.max(0, 1 - dot);
        return ((long) Float.floatToIntBits(distance) << 32) | Integer.toUnsignedLong(b);
    }

    int[] nearestInPrefix(int target, int exclusiveEnd) {
        var keys = new long[exclusiveEnd - (target < exclusiveEnd ? 1 : 0)];
        int count = 0;
        for (int i = 0; i < exclusiveEnd; i++) if (i != target) keys[count++] = scoreKey(target, i);
        return nearest(keys);
    }

    int[] select(int target, int[] before, int[] additions) {
        var keys = new long[before.length + additions.length];
        int count = 0;
        for (int id : before) keys[count++] = scoreKey(target, id);
        for (int id : additions) keys[count++] = scoreKey(target, id);
        return nearest(keys);
    }

    int[] nearest(long[] keys) {
        Arrays.sort(keys);
        int[] result = new int[Math.min(degree, keys.length)];
        for (int i = 0; i < result.length; i++) result[i] = (int) keys[i];
        return result;
    }

    void update(Node node, Proposal p, Policy policy, Counts counts) {
        var sources = p.sources();
        if (policy == Policy.LOCKED) {
            long start = System.nanoTime();
            synchronized (node) {
                long acquired = System.nanoTime();
                counts.enterNanos += acquired - start;
                counts.monitorEntries++;
                counts.scores += node.neighbors.length + sources.length;
                int[] next = select(p.target(), node.neighbors, sources);
                if (!Arrays.equals(node.neighbors, next)) {
                    node.neighbors = next;
                    counts.publications++;
                }
                counts.holdNanos += System.nanoTime() - acquired;
            }
            return;
        }
        for (;;) {
            int[] snapshot = node.neighbors;
            counts.scores += snapshot.length + sources.length;
            int[] next = select(p.target(), snapshot, sources);
            boolean changed = !Arrays.equals(snapshot, next);
            long start = System.nanoTime();
            synchronized (node) {
                long acquired = System.nanoTime();
                counts.enterNanos += acquired - start;
                counts.monitorEntries++;
                if (node.neighbors == snapshot) {
                    if (changed) {
                        node.neighbors = next;
                        counts.publications++;
                    }
                    counts.holdNanos += System.nanoTime() - acquired;
                    return;
                }
                counts.retries++;
                counts.holdNanos += System.nanoTime() - acquired;
            }
        }
    }

    static List<Proposal> group(List<Proposal> edges) {
        var incoming = new LinkedHashMap<Integer, List<Integer>>();
        for (var edge : edges)
            incoming.computeIfAbsent(edge.target(), unused -> new ArrayList<>()).add(edge.sources()[0]);
        var result = new ArrayList<Proposal>(incoming.size());
        incoming.forEach((target, sources) -> result.add(new Proposal(target, ids(sources))));
        return result;
    }

    void trial(Case test, int repeat, boolean warmup) throws Exception {
        Node[] nodes = Arrays.stream(initial).map(Node::new).toArray(Node[]::new);
        var total = new Counts();
        long elapsed;
        String threadPrefix = "graph-" + test.policy() + "-w" + test.workers() + "-r" + repeat + "-t";
        var factory = Thread.ofPlatform().name(threadPrefix, 0).factory();
        try (var pool = (ThreadPoolExecutor) Executors.newFixedThreadPool(test.workers(), factory)) {
            pool.prestartAllCoreThreads();
            long start = System.nanoTime();
            for (var batch : batches) {
                // Grouping time, dispatch and batch completion are included in kernel_ms.
                var proposals = test.policy() == Policy.GROUPED ? group(batch.edges()) : batch.edges();
                var tasks = new ArrayList<Callable<Counts>>();
                for (int worker = 0; worker < test.workers(); worker++) {
                    int from = worker * proposals.size() / test.workers();
                    int to = (worker + 1) * proposals.size() / test.workers();
                    tasks.add(() -> {
                        var counts = new Counts();
                        for (int i = from; i < to; i++) {
                            var p = proposals.get(i);
                            update(nodes[p.target()], p, test.policy(), counts);
                        }
                        return counts;
                    });
                }
                for (var result : pool.invokeAll(tasks)) total.add(result.get());
            }
            elapsed = System.nanoTime() - start;
        }
        for (int i = 0; i < nodes.length; i++)
            if (!Arrays.equals(expected[i], nodes[i].neighbors))
                throw new AssertionError("Incorrect neighbor list at vertex " + i + " in " + test);
        if (!warmup) System.out.printf(Locale.ROOT,
                "%d,%d,%s,%d,%d,%d,%d,%d,%d,%d,%d,%d,%d,%.3f%n",
                repeat, test.workers(), test.policy(), baseSize, vectors.length - baseSize, edgeCount,
                distinctTargetsByBatch, total.monitorEntries, total.enterNanos, total.holdNanos, total.retries,
                total.publications, total.scores, elapsed / 1e6);
    }

    static float[][] read(Path path) throws Exception {
        var seen = new HashSet<String>();
        var vectors = new ArrayList<float[]>();
        try (var reader = Files.newBufferedReader(path)) {
            String line;
            int lineNo = 0;
            while ((line = reader.readLine()) != null) {
                lineNo++;
                if (line.isBlank() || line.startsWith("#")) continue;
                int tab = line.indexOf('\t');
                if (tab < 1 || !seen.add(line.substring(0, tab)))
                    throw new IllegalArgumentException("Expected a unique ID and a tab on line " + lineNo);
                String[] tokens = line.substring(tab + 1).strip().split("\\s+");
                float[] vector = new float[tokens.length];
                if (!vectors.isEmpty() && vector.length != vectors.getFirst().length)
                    throw new IllegalArgumentException("Dimension mismatch on line " + lineNo);
                double normSquared = 0;
                for (int i = 0; i < vector.length; i++) {
                    vector[i] = Float.parseFloat(tokens[i]);
                    normSquared += (double) vector[i] * vector[i];
                }
                if (normSquared == 0 || !Double.isFinite(normSquared))
                    throw new IllegalArgumentException("Invalid cosine input on line " + lineNo);
                double norm = Math.sqrt(normSquared);
                for (int i = 0; i < vector.length; i++) vector[i] = (float) (vector[i] / norm);
                vectors.add(vector);
            }
        }
        return vectors.toArray(float[][]::new);
    }

    public static void main(String[] args) throws Exception {
        if (args.length == 0 || args.length > 5 || args[0].equals("--help")) {
            System.err.println("Usage: java GraphUpdateBench.java vectors.tsv [neighbors=8] [base-size=auto] [repeats=5] [batch-size=64]");
            if (args.length == 1 && args[0].equals("--help")) return;
            System.exit(2);
        }
        var vectors = read(Path.of(args[0]));
        int degree = args.length > 1 ? Integer.parseInt(args[1]) : 8;
        int base = args.length > 2 && !args[2].equals("auto") ? Integer.parseInt(args[2]) : vectors.length / 2;
        int repeats = args.length > 3 ? Integer.parseInt(args[3]) : 5;
        int batch = args.length > 4 ? Integer.parseInt(args[4]) : 64;
        if (repeats < 1) throw new IllegalArgumentException("repeats must be positive");
        var bench = new GraphUpdateBench(vectors, degree, base, batch);
        var cases = new ArrayList<Case>();
        for (int workers : new int[]{1, 2, 4})
            for (var policy : Policy.values()) cases.add(new Case(workers, policy));
        System.out.println("rep,workers,policy,base_nodes,new_nodes,edge_proposals,distinct_targets_by_batch,monitor_entries,monitor_enter_ns_sum,monitor_hold_ns_sum,retries,published_lists,cosine_scores,kernel_ms");
        for (int repeat = 0; repeat <= repeats; repeat++) {
            Collections.shuffle(cases, new Random(20261202L + repeat));
            for (var test : cases) bench.trial(test, repeat, repeat == 0);
        }
    }
}
