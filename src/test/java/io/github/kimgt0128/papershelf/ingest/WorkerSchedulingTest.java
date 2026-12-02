package io.github.kimgt0128.papershelf.ingest;

import java.time.Instant;
import java.util.List;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;
import org.junit.jupiter.api.Test;
import org.springframework.scheduling.config.ScheduledTaskRegistrar;
import org.springframework.scheduling.support.SimpleTriggerContext;

import static org.assertj.core.api.Assertions.assertThat;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.when;

class WorkerSchedulingTest {
    @Test
    void pollersClaimInParallelAndDoNotPrefetchWhenAllAreBusy() throws Exception {
        var started = new CountDownLatch(2);
        var release = new CountDownLatch(1);
        var calls = new AtomicInteger();
        var worker = new IngestionWorker(null, null, null, null, null) {
            @Override
            public Poll runOnce() {
                calls.incrementAndGet();
                started.countDown();
                try {
                    release.await();
                } catch (InterruptedException interrupted) {
                    Thread.currentThread().interrupt();
                }
                return Poll.PROCESSED;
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
            assertThat(registrar.getTriggerTaskList()).hasSize(2);
            assertThat(registrar.getFixedDelayTaskList()).hasSize(1);
        } finally {
            registrar.destroy();
            release.countDown();
            scheduler.destroy();
        }
    }

    @Test
    void repeatedContentionBacksOffPerPollerAndResetsAfterWorkOrAnEmptyQueue() {
        var worker = mock(IngestionWorker.class);
        var busy = IngestionWorker.Poll.CONTENDED;
        when(worker.runOnce()).thenReturn(busy, busy, busy, busy, IngestionWorker.Poll.PROCESSED,
                busy, IngestionWorker.Poll.IDLE);
        var poller = new WorkerScheduling.TicketPoller(worker, 100);
        var other = new WorkerScheduling.TicketPoller(worker, 100);
        var end = Instant.EPOCH;
        var context = new SimpleTriggerContext(end, end, end);
        for (int ceiling : List.of(200, 400, 800, 800, 100, 200, 100)) {
            poller.run();
            long delay = poller.nextExecution(context).toEpochMilli();
            if (ceiling == 100) assertThat(delay).isEqualTo(100);
            else assertThat(delay).isBetween(ceiling / 2 + 1L, (long) ceiling);
            assertThat(other.nextExecution(context)).isEqualTo(end.plusMillis(100));
        }
    }
}
