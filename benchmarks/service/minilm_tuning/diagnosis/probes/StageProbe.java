package bench;

import java.lang.management.ManagementFactory;
import java.lang.management.ThreadMXBean;
import java.util.Arrays;
import java.util.HashSet;

/** Per-paper successful spans. Each physical JDBC commit finalizes exactly one indexed or stored paper. */
public final class StageProbe {
    private static final ThreadMXBean MX = ManagementFactory.getThreadMXBean();
    private static final ThreadLocal<StageProbe> CURRENT = new ThreadLocal<>();
    private static final String[] LABEL = {"window","model","input","onnx","output","prepare","insert","commit","chunk","paper"};
    private static long[] before;
    private final long[] wall = new long[LABEL.length], cpu = new long[LABEL.length];
    private final StringBuilder rows = new StringBuilder();
    private final String key, kind;
    private final long tid = threadId();
    private final long javaId = Thread.currentThread().threadId();
    private final long blockedStart = MX.getThreadInfo(javaId).getBlockedTime();
    static {
        System.load(System.getenv("STAGE_NATIVE"));
        if (!MX.isCurrentThreadCpuTimeSupported() || !MX.isThreadContentionMonitoringSupported())
            throw new IllegalStateException("Required CPU/monitor counters unavailable");
        MX.setThreadCpuTimeEnabled(true);
        MX.setThreadContentionMonitoringEnabled(true);
    }
    private static native long threadId();
    private static native long[] threadIds();
    private static native void anchor(long nano);
    private StageProbe(String key, String kind) { this.key=key; this.kind=kind; }
    public static void paper(String id,int version,String kind) {
        if (CURRENT.get()!=null) throw new IllegalStateException("Previous paper did not commit");
        CURRENT.set(new StageProbe(id+"v"+version,kind));
        anchor(System.nanoTime());
        start(9);
    }
    public static void sessionStart() { before=threadIds(); }
    public static void sessionEnd() {
        var previous=new HashSet<Long>();
        for(long id:before) previous.add(id);
        long[] created=Arrays.stream(threadIds()).filter(id->!previous.contains(id)).toArray();
        System.out.println("SESSION_THREADS "+Arrays.toString(created));
    }
    public static void start(int stage) {
        var p=CURRENT.get();
        if(p!=null){
            p.cpu[stage]=MX.getCurrentThreadCpuTime();
            p.wall[stage]=System.nanoTime();
        }
    }
    public static void end(int stage) {
        long now=System.nanoTime();
        var p=CURRENT.get();
        if(p==null) return;
        if(p.wall[stage]==0) throw new IllegalStateException("Unmatched stage "+stage);
        long used=MX.getCurrentThreadCpuTime()-p.cpu[stage];
        p.rows.append(' ').append(LABEL[stage]).append(',').append(p.wall[stage])
                .append(',').append(now).append(',').append(used);
        p.wall[stage]=0;
        if(stage==7){
            end(9);
            long blocked=MX.getThreadInfo(p.javaId).getBlockedTime()-p.blockedStart;
            System.out.println("STAGES "+p.key+" "+p.kind+" "+p.tid+" "+blocked+p.rows);
            CURRENT.remove();
        }
    }
}
