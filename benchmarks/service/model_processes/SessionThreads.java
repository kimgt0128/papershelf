import java.nio.file.Files;
import java.nio.file.Path;
import org.springframework.asm.*;

/** Build a benchmark-only copy of the installed Spring AI adapter with one ORT option added. */
public class SessionThreads {
    public static void main(String[] args) throws Exception {
        String resource = "org/springframework/ai/transformers/TransformersEmbeddingModel.class";
        ClassReader reader;
        try (var stream = SessionThreads.class.getClassLoader().getResourceAsStream(resource)) {
            reader = new ClassReader(stream);
        }
        var writer = new ClassWriter(reader, ClassWriter.COMPUTE_MAXS);
        int[] insertions = {0};
        reader.accept(new ClassVisitor(Opcodes.ASM9, writer) {
            @Override
            public MethodVisitor visitMethod(int access, String name, String desc, String sig, String[] ex) {
                var original = super.visitMethod(access, name, desc, sig, ex);
                if (!name.equals("afterPropertiesSet") || !desc.equals("()V")) return original;
                return new MethodVisitor(Opcodes.ASM9, original) {
                    @Override
                    public void visitMethodInsn(int op, String owner, String method, String type, boolean iface) {
                        super.visitMethodInsn(op, owner, method, type, iface);
                        if (op == Opcodes.INVOKESPECIAL && owner.equals("ai/onnxruntime/OrtSession$SessionOptions")
                                && method.equals("<init>") && type.equals("()V")) {
                            super.visitInsn(Opcodes.DUP);
                            super.visitInsn(Opcodes.ICONST_2);
                            super.visitMethodInsn(Opcodes.INVOKEVIRTUAL, owner, "setIntraOpNumThreads", "(I)V", false);
                            insertions[0]++;
                        }
                    }
                };
            }
        }, 0);
        if (insertions[0] != 1) throw new IllegalStateException("Unexpected Spring AI session factory");
        var target = Path.of(args[0], resource);
        Files.createDirectories(target.getParent());
        Files.write(target, writer.toByteArray());
    }
}
