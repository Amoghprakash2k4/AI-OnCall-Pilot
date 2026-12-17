package com.oncall.order;

import java.math.BigDecimal;

import jakarta.validation.constraints.NotNull;
import jakarta.validation.constraints.Positive;

/** Request/response shapes of the orders API. */
public final class Orders {

    private Orders() {
    }

    public record CreateRequest(@NotNull @Positive Long customerId,
                                @NotNull @Positive BigDecimal amount,
                                String couponCode) {
    }

    public record Order(Long id, Long customerId, BigDecimal amount, String couponCode,
                        String status, String paymentId) {

        static Order from(OrderEntity e) {
            return new Order(e.getId(), e.getCustomerId(), e.getAmount(), e.getCouponCode(),
                    e.getStatus(), e.getPaymentId());
        }
    }
}
