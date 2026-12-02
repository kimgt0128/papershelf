package io.github.kimgt0128.papershelf.ingest;

import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;
import org.junit.jupiter.api.Test;
import org.springframework.scheduling.config.ScheduledTaskRegistrar;

import static org.assertj.core.api.Assertions.assertThat;

class WorkerSchedulingTest {
    @Test
    void pollersClaimInParallelAndDoNotPrefetchWhenAllAreBusy() throws Exception {
        var started = new CountDownLatch(2);
        var release = new CountDownLatch(1);
        var calls = new AtomicInteger();
        var worker = new IngestionWorker(null, null, null, null, null) {
            @Override
            public void runOnce() {
                calls.incrementAndGet();
                started.countDown();
                try {
                    release.await();
                } catch (InterruptedException interrupted) {
                    Thread.currentThread().interrupt();
                }
            }
        };
        var scheduling = new WorkerScheduling(2, 1);
        var scheduler = scheduling.ingestScheduler();
        var registrar = new ScheduledTaskRegistrar();
        scheduler.initialize();
        try {
            scheduling.ingestSchedules(worker, scheduler).configureTasks(registrar);
            registrar.afterPropertiesSet();
            assertThat(started.await(5, TimeUnit.SECONDS)).isTrue();
            assertThat(calls.get()).isEqualTo(2);
            assertThat(registrar.getFixedDelayTaskList()).hasSize(3); // two pollers and their lease heartbeat
        } finally {
            registrar.destroy();
            release.countDown();
            scheduler.destroy();
        }
    }
}
