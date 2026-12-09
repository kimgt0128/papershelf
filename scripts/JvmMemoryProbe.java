import com.sun.tools.attach.VirtualMachine;
import java.io.BufferedReader;
import java.io.InputStreamReader;
import java.lang.management.GarbageCollectorMXBean;
import java.lang.management.ManagementFactory;
import java.lang.management.MemoryMXBean;
import java.lang.management.RuntimeMXBean;
import java.nio.charset.StandardCharsets;
import java.util.Base64;
import java.util.Comparator;
import java.util.StringJoiner;
import javax.management.remote.JMXConnectorFactory;
import javax.management.remote.JMXServiceURL;

// Local JMX client for jvm_metrics.py. Each input line requests one snapshot.
class JvmMemoryProbe {
    public static void main(String[] args) {
        try {
            monitor(args[0]);
        } catch (Exception error) {
            Throwable cause = error;
            while (cause.getCause() != null) cause = cause.getCause();
            System.err.println("Local JVM probe: " + cause);
            System.exit(1);
        }
    }

    private static void monitor(String pid) throws Exception {
        String address;
        var vm = VirtualMachine.attach(pid);
        try {
            address = vm.startLocalManagementAgent();
        } finally {
            vm.detach();
        }
        try (var connector = JMXConnectorFactory.connect(new JMXServiceURL(address));
             var requests = new BufferedReader(new InputStreamReader(System.in, StandardCharsets.UTF_8))) {
            var server = connector.getMBeanServerConnection();
            var runtime = ManagementFactory.getPlatformMXBean(server, RuntimeMXBean.class);
            var os = ManagementFactory.getPlatformMXBean(server, com.sun.management.OperatingSystemMXBean.class);
            var memory = ManagementFactory.getPlatformMXBean(server, MemoryMXBean.class);
            var collectors = ManagementFactory.getPlatformMXBeans(server, GarbageCollectorMXBean.class).stream()
                    .sorted(Comparator.comparing(GarbageCollectorMXBean::getName)).toList();
            var header = new StringJoiner("\t").add(Long.toString(runtime.getPid()))
                    .add(Long.toString(runtime.getStartTime()));
            for (var collector : collectors) {
                header.add(Base64.getEncoder().encodeToString(collector.getName().getBytes(StandardCharsets.UTF_8)));
            }
            System.out.println(header);
            while (requests.readLine() != null) {
                var heap = memory.getHeapMemoryUsage();
                var nonheap = memory.getNonHeapMemoryUsage();
                var sample = new StringJoiner("\t");
                sample.add(Long.toString(runtime.getUptime()));
                sample.add(Long.toString(os.getProcessCpuTime()));
                for (long bytes : new long[] {heap.getUsed(), heap.getCommitted(), heap.getMax(),
                        nonheap.getUsed(), nonheap.getCommitted()}) {
                    sample.add(Long.toString(bytes));
                }
                for (var collector : collectors) {
                    sample.add(Long.toString(collector.getCollectionCount()));
                    sample.add(Long.toString(collector.getCollectionTime()));
                }
                System.out.println(sample);
            }
        }
    }
}
