package io.github.kimgt0128.papershelf.ingest;

import java.time.Duration;
import java.time.Instant;
import java.util.concurrent.ThreadLocalRandom;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import org.springframework.scheduling.annotation.EnableScheduling;
import org.springframework.scheduling.annotation.SchedulingConfigurer;
import org.springframework.scheduling.Trigger;
import org.springframework.scheduling.TriggerContext;
import org.springframework.scheduling.concurrent.ThreadPoolTaskScheduler;
import org.springframework.scheduling.config.FixedDelayTask;

@Configuration(proxyBeanMethods = false)
@EnableScheduling
@ConditionalOnProperty(name = "papershelf.worker-enabled", havingValue = "true", matchIfMissing = true)
class WorkerScheduling {
    private final int workerCount;
    private final Duration pollDelay;

    WorkerScheduling(@Value("${papershelf.worker-count:1}") int workerCount,
            @Value("${papershelf.poll-ms:1000}") long pollMillis) {
        if (workerCount < 1 || pollMillis < 1 || pollMillis > Long.MAX_VALUE / 8) {
            throw new IllegalArgumentException("worker-count and poll-ms must be positive and 8 × poll-ms must fit in a long");
        }
        this.workerCount = workerCount;
        this.pollDelay = Duration.ofMillis(pollMillis);
    }

    @Bean
    ThreadPoolTaskScheduler ingestScheduler() {
        var scheduler = new ThreadPoolTaskScheduler();
        scheduler.setThreadNamePrefix("ingest-");
        // The extra thread renews leases while all pollers are indexing papers.
        scheduler.setPoolSize(Math.addExact(workerCount, 1));
        return scheduler;
    }

    @Bean
    SchedulingConfigurer ingestSchedules(IngestionWorker worker, ThreadPoolTaskScheduler ingestScheduler) {
        return registrar -> {
            registrar.setTaskScheduler(ingestScheduler);
            for (int i = 0; i < workerCount; i++) {
                var poller = new TicketPoller(worker, pollDelay.toMillis());
                registrar.addTriggerTask(poller, poller);
            }
            Duration heartbeat = Duration.ofMinutes(1);
            registrar.addFixedDelayTask(new FixedDelayTask(worker::renewActiveLeases, heartbeat, heartbeat));
        };
    }

    static final class TicketPoller implements Runnable, Trigger {
        private static final Logger log = LoggerFactory.getLogger(TicketPoller.class);
        private final IngestionWorker worker;
        private final long pollMillis;
        private int consecutiveContentions;

        TicketPoller(IngestionWorker worker, long pollMillis) {
            this.worker = worker;
            this.pollMillis = pollMillis;
        }

        @Override
        public void run() {
            consecutiveContentions = worker.runOnce() == IngestionWorker.Poll.CONTENDED
                    ? Math.min(3, consecutiveContentions + 1) : 0;
        }

        @Override
        public Instant nextExecution(TriggerContext context) {
            var last = context.lastCompletion();
            if (last == null) return context.getClock().instant();
            if (consecutiveContentions == 0) return last.plusMillis(pollMillis);
            long ceiling = pollMillis * (1L << consecutiveContentions);
            long delay = ThreadLocalRandom.current().nextLong(ceiling / 2, ceiling) + 1;
            log.atDebug().addKeyValue("retry_delay_ms", delay).log("ingest.claim.backoff");
            return last.plusMillis(delay);
        }
    }
}
