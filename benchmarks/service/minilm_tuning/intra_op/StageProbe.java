package bench;

import ai.onnxruntime.OrtEnvironment;
import ai.onnxruntime.OrtException;
import ai.onnxruntime.OrtSession;
import java.util.Arrays;
import java.util.Set;
import java.util.stream.Collectors;

public class StageProbe {
    static {
        System.load(System.getProperty("bench.threadProbe"));
    }

    private static native long[] threadIds();

    public static OrtSession create(OrtEnvironment env, byte[] model, OrtSession.SessionOptions options)
            throws OrtException {
        String mode = System.getProperty("bench.intraOp");
        boolean setExplicitly = false;
        if ("intra4".equals(mode)) {
            options.setIntraOpNumThreads(4);
            setExplicitly = true;
        } else if (!"default".equals(mode)) {
            throw new IllegalArgumentException("Unknown intra-op condition: " + mode);
        }
        Set<Long> before = Arrays.stream(threadIds()).boxed().collect(Collectors.toSet());
        OrtSession session = env.createSession(model, options);
        long[] created = Arrays.stream(threadIds()).filter(id -> !before.contains(id)).toArray();
        System.out.printf("BENCH_ORT_OPTIONS {\"mode\":\"%s\",\"setterCalled\":%s,\"requestedIntraOp\":%s,"
                + "\"newNativeThreads\":%d,\"threadIds\":%s}%n", mode, setExplicitly,
                setExplicitly ? "4" : "null", created.length, Arrays.toString(created));
        return session;
    }
}
