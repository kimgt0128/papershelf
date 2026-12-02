package bench.apple;

import java.nio.file.Files;
import java.nio.file.Path;
import java.util.Map;
import java.util.HashMap;
import java.util.Collections;
import ai.onnxruntime.*;
import org.springframework.asm.*;

/** The same adapter for both sides; configure its existing options before its single createSession. */
public final class ProviderPatch {
    public static OrtSession.SessionOptions configure(OrtSession.SessionOptions options) throws OrtException {
        String provider = System.getProperty("bench.provider");
        String profile = System.getProperty("bench.profile");
        if ("coreml".equals(provider)) {
            var config = new HashMap<>(Map.of("ModelFormat", System.getProperty("bench.format","NeuralNetwork"),
                    "MLComputeUnits", System.getProperty("bench.units","CPUAndGPU"),
                    "ProfileComputePlan", profile == null ? "0" : "1"));
            String cache = System.getProperty("bench.planCache");
            if (cache != null) config.put("ModelCacheDirectory", cache);
            options.addCoreML(config);
        } else if (!"cpu".equals(provider)) {
            throw new IllegalArgumentException("Unknown provider " + provider);
        }
        if (profile != null) {
            options.setSessionLogLevel(OrtLoggingLevel.ORT_LOGGING_LEVEL_INFO);
            options.enableProfiling(profile);
        }
        System.out.println("BENCH_PROVIDER " + provider + " available=" + OrtEnvironment.getAvailableProviders());
        return options;
    }

    public static void main(String[] args) throws Exception {
        String cls = "org/springframework/ai/transformers/TransformersEmbeddingModel.class";
        var source = Collections.list(ProviderPatch.class.getClassLoader().getResources(cls)).stream()
                .filter(url -> url.getProtocol().equals("jar") && url.toString().contains("/spring-ai-transformers-2.0.2.jar!"))
                .findFirst().orElseThrow();
        try (var input = source.openStream()) {
            var reader = new ClassReader(input);
            var writer = new ClassWriter(reader,0);
            int[] matches = {0};
            reader.accept(new ClassVisitor(Opcodes.ASM9,writer) {
                public MethodVisitor visitMethod(int a,String name,String desc,String sig,String[] ex) {
                    var dest = super.visitMethod(a,name,desc,sig,ex);
                    if (!name.equals("afterPropertiesSet")) return dest;
                    return new MethodVisitor(Opcodes.ASM9,dest) {
                        public void visitMethodInsn(int op,String owner,String method,String descriptor,boolean iface) {
                            if (owner.equals("ai/onnxruntime/OrtEnvironment") && method.equals("createSession")
                                    && descriptor.equals("([BLai/onnxruntime/OrtSession$SessionOptions;)Lai/onnxruntime/OrtSession;")) {
                                String opts = "Lai/onnxruntime/OrtSession$SessionOptions;";
                                super.visitMethodInsn(Opcodes.INVOKESTATIC,"bench/apple/ProviderPatch","configure","("+opts+")"+opts,false);
                                matches[0]++;
                            }
                            super.visitMethodInsn(op,owner,method,descriptor,iface);
                        }
                    };
                }
            },0);
            if (matches[0] != 1) throw new IllegalStateException("Unexpected session count " + matches[0]);
            Path out = Path.of(args[0],cls);
            Files.createDirectories(out.getParent());
            Files.write(out,writer.toByteArray());
        }
    }
}
