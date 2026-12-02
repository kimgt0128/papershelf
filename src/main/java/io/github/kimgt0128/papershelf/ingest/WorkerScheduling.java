package io.github.kimgt0128.papershelf.ingest;

import java.time.Duration;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import org.springframework.scheduling.annotation.EnableScheduling;
import org.springframework.scheduling.annotation.SchedulingConfigurer;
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
        if (workerCount < 1 || pollMillis < 1) {
            throw new IllegalArgumentException("worker-count and poll-ms must be positive");
        }
        this.workerCount = workerCount;
        this.pollDelay = Duration.ofMillis(pollMillis);
    }

    @Bean
    ThreadPoolTaskScheduler ingestScheduler() {
        var scheduler = new ThreadPoolTaskScheduler();
        scheduler.setThreadNamePrefix("ingest-");
        // Each poller holds at most one shard. The extra thread renews active leases.
        scheduler.setPoolSize(Math.addExact(workerCount, 1));
        return scheduler;
    }

    @Bean
    SchedulingConfigurer ingestSchedules(IngestionWorker worker, ThreadPoolTaskScheduler ingestScheduler) {
        return registrar -> {
            registrar.setTaskScheduler(ingestScheduler);
            for (int i = 0; i < workerCount; i++) {
                registrar.addFixedDelayTask(worker::runOnce, pollDelay);
            }
            Duration heartbeat = Duration.ofMinutes(1);
            registrar.addFixedDelayTask(new FixedDelayTask(worker::renewActiveLeases, heartbeat, heartbeat));
        };
    }
}
