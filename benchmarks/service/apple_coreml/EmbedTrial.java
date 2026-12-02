package io.github.kimgt0128.papershelf.index;

import io.github.kimgt0128.papershelf.corpus.CorpusManifest;
import java.lang.reflect.Method;
import java.nio.file.*;
import java.util.*;
import java.util.concurrent.*;

public final class EmbedTrial {
    private final Method window = PassageVectorWriter.class.getDeclaredMethod("embedWindow", List.class);
    private final PassageVectorWriter writer;
    private final SectionAwareChunker chunker;
    private final CorpusManifest corpus;
    private final PaperHtmlParser parser = new PaperHtmlParser();

    EmbedTrial(SectionAwareChunker chunker, PassageVectorWriter writer, Path shards) throws Exception {
        window.setAccessible(true);
        this.writer = writer;
        this.chunker = chunker;
        corpus = new CorpusManifest(shards);
    }

    private List<List<SectionAwareChunker.Chunk>> load(String shard) throws Exception {
        var papers = new ArrayList<List<SectionAwareChunker.Chunk>>();
        for (var paper : corpus.papers(shard))
            papers.add(chunker.split(parser.parse(Files.readString(paper.html()),paper.source())));
        return papers;
    }

    private List<float[][]> encode(List<List<SectionAwareChunker.Chunk>> papers) throws Exception {
        var blocks = new ArrayList<float[][]>();
        for (var chunks : papers) {
            for (int i=0; i<chunks.size(); i+=64) {
                var block = chunks.subList(i,Math.min(i+64,chunks.size()));
                float[][] output = (float[][])window.invoke(writer,block);
                if (block.size()!=output.length) throw new IllegalStateException("Batch count");
                blocks.add(output);
            }
        }
        return blocks;
    }

    private List<List<List<SectionAwareChunker.Chunk>>> fourPapers(Path shards) throws Exception {
        var inputs=new ArrayList<List<List<SectionAwareChunker.Chunk>>>();
        try (var dirs=Files.list(shards)) {
            for (var dir:dirs.filter(p->p.getFileName().toString().startsWith("pilot-")).sorted().limit(4).toList()) {
                String name=dir.getFileName().toString();
                inputs.add(load(name).subList(0,1));
                System.out.println("SAMPLE_PAPER "+corpus.papers(name).getFirst().html().getFileName());
            }
        }
        if (inputs.size()!=4) throw new IllegalStateException("Need four shards");
        return inputs;
    }

    private void compareUnits(Path shards) throws Exception {
        var tasks=new ArrayList<Callable<List<float[][]>>>();
        int expected=0;
        for (var item:fourPapers(shards)) {
            expected+=item.getFirst().size();
            tasks.add(()->encode(item));
        }
        try (var pool=(ThreadPoolExecutor)Executors.newFixedThreadPool(4)) {
            pool.prestartAllCoreThreads();
            for (var job:pool.invokeAll(tasks)) job.get();
            long start=System.nanoTime();
            var measured=pool.invokeAll(tasks);
            long elapsed=System.nanoTime()-start;
            int count=0;
            for (var job:measured) for (var batch:job.get()) for (var vector:batch) {
                double norm=0;
                for (float value:vector) norm+=value*value;
                if (vector.length!=384 || !Double.isFinite(norm) || norm<=0) throw new IllegalStateException("Invalid output");
                count++;
            }
            if(count!=expected) throw new IllegalStateException("Sample count");
            System.out.printf(Locale.ROOT,"SAMPLE_RESULT vectors=%d elapsedNs=%d%n",count,elapsed);
        }
    }

    private void run(Path shards, boolean diagnostic) throws Exception {
        var warmup = load("warmup");
        encode(warmup);
        if (diagnostic) {
            boolean four=Boolean.getBoolean("bench.four");
            var inputs=new ArrayList<List<List<SectionAwareChunker.Chunk>>>();
            if (four) inputs.addAll(fourPapers(shards));
            else inputs.add(warmup);
            System.out.println("DIAG_READY pid="+ProcessHandle.current().pid());
            String gate=System.getProperty("bench.gate");
            if (gate!=null) while (!Files.exists(Path.of(gate))) Thread.sleep(100);
            long deadline=System.nanoTime()+Long.getLong("bench.diagSeconds",3)*1_000_000_000L;
            int repeats=0;
            try (var pool=Executors.newFixedThreadPool(inputs.size())) {
                do {
                    var jobs=new ArrayList<Callable<List<float[][]>>>();
                    for(var item:inputs) jobs.add(()->encode(item));
                    for(var job:pool.invokeAll(jobs)) job.get();
                    repeats++;
                } while(System.nanoTime()<deadline);
            }
            System.out.println("DIAG_DONE repeats="+repeats);
            return;
        }
        var tasks = new ArrayList<Callable<List<float[][]>>>();
        int expected=0, numPapers=0;
        try (var dirs=Files.list(shards)) {
            for (Path dir : dirs.filter(p->p.getFileName().toString().startsWith("pilot-")).sorted().toList()) {
                var papers=load(dir.getFileName().toString());
                expected+=papers.stream().mapToInt(List::size).sum();
                numPapers+=papers.size();
                tasks.add(()->encode(papers));
            }
        }
        if (expected!=32881 || numPapers!=300 || tasks.size()!=30) throw new IllegalStateException("Corpus mismatch");
        try (var pool=(ThreadPoolExecutor)Executors.newFixedThreadPool(4)) {
            pool.prestartAllCoreThreads();
            long begin=System.nanoTime();
            var results=pool.invokeAll(tasks);
            long nanos=System.nanoTime()-begin;
            int checked=0;
            for (var shard:results) for (var block:shard.get()) for (var v:block) {
                if (v.length!=384) throw new IllegalStateException("Dimensions");
                double norm=0;
                for(float x:v) norm+=x*x;
                if(!Double.isFinite(norm)||norm<=0) throw new IllegalStateException("Invalid vector");
                checked++;
            }
            if(checked!=expected) throw new IllegalStateException("Result count");
            System.out.printf(Locale.ROOT,"BENCH_RESULT papers=%d vectors=%d elapsedNs=%d%n",numPapers,checked,nanos);
        }
    }

    public static void main(String[] args) throws Exception {
        var config=new MiniLmConfiguration();
        Path modelDir=Path.of("models/minilm");
        try (var tokenizer=config.tokenizer(modelDir);var model=config.embeddingModel(modelDir)) {
            model.afterPropertiesSet();
            var chunker=new SectionAwareChunker(tokenizer,256,64,SectionAwareChunker.Strategy.WINDOW);
            var trial=new EmbedTrial(chunker,new PassageVectorWriter(chunker,model,null,16,4),Path.of(args[0]));
            if (args.length>1 && args[1].equals("units")) trial.compareUnits(Path.of(args[0]));
            else trial.run(Path.of(args[0]),args.length>1 && args[1].equals("diagnostic"));
        }
    }
}
