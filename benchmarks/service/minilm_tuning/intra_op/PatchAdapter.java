import java.nio.file.Files;
import java.nio.file.Path;
import org.springframework.asm.*;

public class PatchAdapter {
    public static void main(String[] args) throws Exception {
        String resource = "org/springframework/ai/transformers/TransformersEmbeddingModel.class";
        ClassReader reader;
        try (var stream = PatchAdapter.class.getClassLoader().getResourceAsStream(resource)) {
            reader = new ClassReader(stream);
        }
        var writer = new ClassWriter(reader, 0);
        int[] changed = {0};
        reader.accept(new ClassVisitor(Opcodes.ASM9, writer) {
            public MethodVisitor visitMethod(int access, String name, String descriptor, String signature, String[] exceptions) {
                var method = super.visitMethod(access, name, descriptor, signature, exceptions);
                if (!name.equals("afterPropertiesSet")) return method;
                return new MethodVisitor(Opcodes.ASM9, method) {
                    public void visitMethodInsn(int opcode, String owner, String name, String descriptor, boolean itf) {
                        if (opcode == Opcodes.INVOKEVIRTUAL && owner.equals("ai/onnxruntime/OrtEnvironment")
                                && name.equals("createSession") && descriptor.equals("([BLai/onnxruntime/OrtSession$SessionOptions;)Lai/onnxruntime/OrtSession;")) {
                            super.visitMethodInsn(Opcodes.INVOKESTATIC, "bench/StageProbe", "create",
                                    "(Lai/onnxruntime/OrtEnvironment;" + descriptor.substring(1), false);
                            changed[0]++;
                        } else {
                            super.visitMethodInsn(opcode, owner, name, descriptor, itf);
                        }
                    }
                };
            }
        }, 0);
        if (changed[0] != 1) throw new IllegalStateException("Unexpected number of session factories " + changed[0]);
        var target = Path.of(args[0], resource);
        Files.createDirectories(target.getParent());
        Files.write(target, writer.toByteArray());
    }
}
