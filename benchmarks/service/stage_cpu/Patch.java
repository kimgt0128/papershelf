import java.nio.file.*;
import org.springframework.asm.*;

/** Add observation calls to the exact installed inference adapter and JDBC driver's physical commit. */
public class Patch {
    static final String PROBE="bench/StageProbe";
    public static void main(String[] args) throws Exception {
        for(String clazz:new String[]{"org/springframework/ai/transformers/TransformersEmbeddingModel","org/postgresql/jdbc/PgConnection"}){
            String file=clazz+".class";
            ClassReader r;
            try(var stream=Patch.class.getResourceAsStream("/"+file)){r=new ClassReader(stream);}
            var writer=new ClassWriter(r,ClassWriter.COMPUTE_MAXS);
            int[] hits=new int[3];
            r.accept(new ClassVisitor(Opcodes.ASM9,writer){
                public MethodVisitor visitMethod(int access,String method,String desc,String signature,String[] ex){
                    var original=super.visitMethod(access,method,desc,signature,ex);
                    boolean inference=method.equals("lambda$call$3");
                    boolean commit=method.equals("commit") && desc.equals("()V");
                    boolean init=method.equals("afterPropertiesSet");
                    if(!inference && !commit && !init) return original;
                    return new MethodVisitor(Opcodes.ASM9,original){
                        void hook(String name,int idx){
                            super.visitIntInsn(Opcodes.BIPUSH,idx);
                            super.visitMethodInsn(Opcodes.INVOKESTATIC,PROBE,name,"(I)V",false);
                        }
                        void signal(String name){super.visitMethodInsn(Opcodes.INVOKESTATIC,PROBE,name,"()V",false);}
                        public void visitCode(){super.visitCode();if(inference)hook("start",2);if(commit){hits[1]++;hook("start",7);}}
                        public void visitMethodInsn(int op,String owner,String name,String sig,boolean iface){
                            boolean run=inference && owner.equals("ai/onnxruntime/OrtSession") && name.equals("run");
                            boolean create=init && owner.equals("ai/onnxruntime/OrtEnvironment") && name.equals("createSession");
                            if(run){hits[0]++;hook("end",2);hook("start",3);}
                            if(create){hits[2]++;signal("sessionStart");}
                            super.visitMethodInsn(op,owner,name,sig,iface);
                            if(run){hook("end",3);hook("start",4);}
                            if(create)signal("sessionEnd");
                        }
                        public void visitInsn(int op){
                            if(commit && op==Opcodes.RETURN)hook("end",7);
                            if(inference && op==Opcodes.ARETURN)hook("end",4);
                            super.visitInsn(op);
                        }
                    };
                }
            },0);
            if(clazz.endsWith("PgConnection") ? hits[1]!=1 : (hits[0]!=1 || hits[2]!=1))
                throw new IllegalStateException("Unexpected dependency bytecode "+clazz);
            Path target=Path.of(args[0],file);
            Files.createDirectories(target.getParent());Files.write(target,writer.toByteArray());
        }
    }
}
