package com.oncall.payment;

import java.util.ArrayList;
import java.util.List;
import java.util.Map;

import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.web.bind.annotation.DeleteMapping;
import org.springframework.web.bind.annotation.PutMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RestController;

/**
 * Fault injection for Milestone 4 (cpu_hog scenario). Not for production.
 *  - PUT/DELETE /admin/chaos/cpu {"threads": 8}: busy-loop threads that compete with
 *    request threads for the container's single CPU.
 */
@RestController
@RequestMapping("/admin/chaos")
public class ChaosController {

    private static final Logger log = LoggerFactory.getLogger(ChaosController.class);

    public record Cpu(int threads) {
    }

    private final List<Thread> spinners = new ArrayList<>();
    private volatile boolean spinning;

    @PutMapping("/cpu")
    public synchronized Map<String, Object> startCpu(@RequestBody Cpu cpu) {
        stopCpu();
        spinning = true;
        for (int i = 0; i < Math.max(1, cpu.threads()); i++) {
            Thread t = new Thread(() -> {
                double x = 0;
                while (spinning) {
                    x += Math.sqrt(x + 1); // e.g. a runaway report or regex
                }
            }, "fraud-score-recalc-" + i);
            t.setDaemon(true);
            t.start();
            spinners.add(t);
        }
        return Map.of("cpuThreads", spinners.size());
    }

    @DeleteMapping("/cpu")
    public synchronized Map<String, Object> stopCpu() {
        spinning = false;
        spinners.clear();
        log.info("chaos: cpu hog stopped");
        return Map.of("cpuThreads", 0);
    }
}
