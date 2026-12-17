package com.oncall.payment;

import java.util.concurrent.ThreadLocalRandom;

import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Component;

/**
 * Simulated processing delay and failure rate. Start values come from env
 * (PAYMENT_DELAY_MS, PAYMENT_FAILURE_RATE); PUT /admin/fault changes them at runtime.
 */
@Component
public class FaultSettings {

    private static final Logger log = LoggerFactory.getLogger(FaultSettings.class);

    private volatile long delayMs;
    private volatile double failureRate;

    public FaultSettings(@Value("${app.fault.delay-ms}") long delayMs,
                         @Value("${app.fault.failure-rate}") double failureRate) {
        validate(delayMs, failureRate);
        this.delayMs = delayMs;
        this.failureRate = failureRate;
    }

    public long delayMs() {
        return delayMs;
    }

    public double failureRate() {
        return failureRate;
    }

    public synchronized void update(long newDelayMs, double newFailureRate) {
        validate(newDelayMs, newFailureRate);
        if (newDelayMs != delayMs) {
            log.warn("Simulated processing delay changed: {}ms -> {}ms", delayMs, newDelayMs);
        }
        if (newFailureRate != failureRate) {
            log.warn("Simulated failure rate changed: {} -> {}", failureRate, newFailureRate);
        }
        delayMs = newDelayMs;
        failureRate = newFailureRate;
    }

    /** Decide whether this request should fail. */
    public boolean shouldFail() {
        return ThreadLocalRandom.current().nextDouble() < failureRate;
    }

    static void validate(long delayMs, double failureRate) {
        if (delayMs < 0 || delayMs > 120_000) {
            throw new IllegalArgumentException("delayMs must be 0..120000, got " + delayMs);
        }
        if (failureRate < 0 || failureRate > 1) {
            throw new IllegalArgumentException("failureRate must be 0..1, got " + failureRate);
        }
    }
}
