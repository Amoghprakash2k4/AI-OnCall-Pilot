package com.oncall.order;

import java.math.BigDecimal;
import java.math.RoundingMode;
import java.util.HashMap;
import java.util.Map;

import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Component;

/**
 * Applies coupon discounts.
 *
 * FAULT INJECTION (bad_deploy scenario): versions listed in BUGGY_VERSIONS (default
 * "1.1.0") simulate a refactor that dropped the rate for "SAVE10", so every order with
 * that coupon (~30% of creates in the load test) throws a NullPointerException.
 * Version 1.0.0 is correct. Deploying 1.1.0 changes no config: only the code path differs.
 */
@Component
public class DiscountCalculator {

    private final Map<String, BigDecimal> rates = new HashMap<>();

    public DiscountCalculator(@Value("${app.version}") String version,
                              @Value("${app.buggy-versions:1.1.0}") String buggyVersions) {
        boolean buggy = java.util.Arrays.asList(buggyVersions.split(",")).contains(version);
        rates.put("SAVE10", buggy ? null : new BigDecimal("0.10"));
        rates.put("SAVE20", new BigDecimal("0.20"));
    }

    public BigDecimal applyCoupon(BigDecimal amount, String couponCode) {
        if (couponCode == null || !rates.containsKey(couponCode)) {
            return amount;
        }
        BigDecimal rate = rates.get(couponCode);
        return amount.subtract(amount.multiply(rate)).setScale(2, RoundingMode.HALF_UP);
    }
}
