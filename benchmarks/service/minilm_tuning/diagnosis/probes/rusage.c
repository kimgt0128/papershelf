#include <libproc.h>
#include <mach/mach_time.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/resource.h>

int main(int argc, char **argv) {
    if (argc != 2) return 2;
    struct rusage_info_v6 usage = {0};
    mach_timebase_info_data_t timebase;
    if (proc_pid_rusage(atoi(argv[1]), RUSAGE_INFO_V6, (rusage_info_t *)&usage) != 0
            || mach_timebase_info(&timebase) != KERN_SUCCESS) return 1;
    double ms_per_tick = (double)timebase.numer / timebase.denom / 1000000.0;
    printf("{\"userMs\":%.6f,\"systemMs\":%.6f,\"runnableIncludingRunningMs\":%.6f,"
           "\"perfClusterCpuMs\":%.6f,\"cycles\":%llu,\"instructions\":%llu,\"ticksNumer\":%u,\"ticksDenom\":%u}\n",
           usage.ri_user_time * ms_per_tick, usage.ri_system_time * ms_per_tick,
           usage.ri_runnable_time * ms_per_tick,
           (usage.ri_user_ptime + usage.ri_system_ptime) * ms_per_tick,
           (unsigned long long)usage.ri_cycles, (unsigned long long)usage.ri_instructions,
           timebase.numer, timebase.denom);
    return 0;
}
