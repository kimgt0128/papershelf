#include <jni.h>
#include <pthread.h>
#include <mach/mach.h>
#include <os/signpost.h>

JNIEXPORT jlong JNICALL Java_bench_StageProbe_threadId(JNIEnv *env,jclass cls) {
    uint64_t tid=0;
    pthread_threadid_np(NULL,&tid);
    return tid;
}
JNIEXPORT jlongArray JNICALL Java_bench_StageProbe_threadIds(JNIEnv *env,jclass cls) {
    thread_act_array_t threads;
    mach_msg_type_number_t n=0;
    if(task_threads(mach_task_self(),&threads,&n)!=KERN_SUCCESS) return NULL;
    jlongArray array=(*env)->NewLongArray(env,n);
    for(unsigned i=0;i<n;i++){
        thread_identifier_info_data_t info={0};
        mach_msg_type_number_t count=THREAD_IDENTIFIER_INFO_COUNT;
        thread_info(threads[i],THREAD_IDENTIFIER_INFO,(thread_info_t)&info,&count);
        jlong tid=info.thread_id;
        (*env)->SetLongArrayRegion(env,array,i,1,&tid);
        mach_port_deallocate(mach_task_self(),threads[i]);
    }
    vm_deallocate(mach_task_self(),(vm_address_t)threads,n*sizeof(*threads));
    return array;
}
static os_log_t logger;
__attribute__((constructor)) static void init_log(void){
    logger=os_log_create("papershelf.bench.stage","PointsOfInterest");
}
JNIEXPORT void JNICALL Java_bench_StageProbe_anchor(JNIEnv *env,jclass cls,jlong nano) {
    os_signpost_event_emit(logger,OS_SIGNPOST_ID_EXCLUSIVE,"StageClock","nano=%{public}lld", (long long)nano);
}
