package com.oncall.order;

import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.concurrent.Executors;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.ScheduledFuture;
import java.util.concurrent.TimeUnit;

import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.web.bind.annotation.DeleteMapping;
import org.springframework.web.bind.annotation.PutMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;

/**
 * Fault injection for Milestone 4. Not for production.
 *  - PUT/DELETE /admin/chaos/leak  {"mbPerSecond": 4, "maxMb": 300}  memory_leak scenario
 *    (capped, so the heap fills to ~95% and the JVM degrades instead of dying)
 *  - PUT/DELETE /admin/chaos/noise {"linesPerSecond": 5} noisy_but_healthy scenario
 */
@RestController
@RequestMapping("/admin/chaos")
public class ChaosController {

    // A separate logger name, so the noise looks like it comes from a real component.
    private static final Logger rates = LoggerFactory.getLogger("com.oncall.order.ExchangeRateCache");
    private static final Logger log = LoggerFactory.getLogger(ChaosController.class);

    public record Leak(int mbPerSecond, int maxMb) {
    }

    public record Noise(int linesPerSecond) {
    }

    private final ScheduledExecutorService scheduler = Executors.newScheduledThreadPool(2);
    private final List<byte[]> leaked = new ArrayList<>(); // never released: that's the leak
    private ScheduledFuture<?> leakTask;
    private ScheduledFuture<?> noiseTask;

    @PutMapping("/leak")
    public synchronized Map<String, Object> startLeak(@RequestBody Leak leak) {
        stopLeakTask();
        int chunk = Math.max(1, leak.mbPerSecond()) * 1024 * 1024 / 10;
        long maxChunks = (long) Math.max(1, leak.maxMb()) * 1024 * 1024 / chunk;
        leakTask = scheduler.scheduleAtFixedRate(() -> {
            synchronized (leaked) {
                if (leaked.size() >= maxChunks) {
                    return;
                }
            }
            byte[] block = new byte[chunk];
            java.util.Arrays.fill(block, (byte) 1); // touch the memory so it is really used
            synchronized (leaked) {
                leaked.add(block); // e.g. a cache that is filled but never evicted
            }
        }, 0, 100, TimeUnit.MILLISECONDS);
        return Map.of("leaking", true, "mbPerSecond", leak.mbPerSecond(), "maxMb", leak.maxMb());
    }

    @DeleteMapping("/leak")
    public synchronized Map<String, Object> stopLeak() {
        stopLeakTask();
        synchronized (leaked) {
            leaked.clear();
        }
        System.gc();
        log.info("chaos: leak stopped and memory released");
        return Map.of("leaking", false);
    }

    @PutMapping("/noise")
    public synchronized Map<String, Object> startNoise(@RequestBody Noise noise) {
        stopNoiseTask();
        long periodMs = Math.max(1, 1000 / Math.max(1, noise.linesPerSecond()));
        noiseTask = scheduler.scheduleAtFixedRate(() -> rates.error(
                "Failed to refresh exchange-rate cache from rates-provider: Connection refused "
                        + "(serving cached rates; non-critical, used only for reporting)"),
                0, periodMs, TimeUnit.MILLISECONDS);
        return Map.of("noise", true, "linesPerSecond", noise.linesPerSecond());
    }

    @DeleteMapping("/noise")
    public synchronized Map<String, Object> stopNoise() {
        stopNoiseTask();
        return Map.of("noise", false);
    }

    private void stopLeakTask() {
        if (leakTask != null) {
            leakTask.cancel(false);
            leakTask = null;
        }
    }

    private void stopNoiseTask() {
        if (noiseTask != null) {
            noiseTask.cancel(false);
            noiseTask = null;
        }
    }
}
