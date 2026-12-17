package com.oncall.order;

import java.math.BigDecimal;
import java.time.Instant;

import jakarta.persistence.Column;
import jakarta.persistence.Entity;
import jakarta.persistence.GeneratedValue;
import jakarta.persistence.GenerationType;
import jakarta.persistence.Id;
import jakarta.persistence.Index;
import jakarta.persistence.Table;

/** A row in the "orders" table. Status: PENDING -> PAID or FAILED. */
@Entity
@Table(name = "orders", indexes = @Index(name = "idx_orders_customer", columnList = "customerId"))
public class OrderEntity {

    @Id
    @GeneratedValue(strategy = GenerationType.IDENTITY)
    private Long id;

    @Column(nullable = false)
    private Long customerId;

    @Column(nullable = false, precision = 12, scale = 2)
    private BigDecimal amount;

    private String couponCode;

    @Column(nullable = false)
    private String status;

    private String paymentId;

    @Column(nullable = false)
    private Instant createdAt;

    protected OrderEntity() {
        // for JPA
    }

    static OrderEntity pending(Orders.CreateRequest request) {
        OrderEntity e = new OrderEntity();
        e.customerId = request.customerId();
        e.amount = request.amount();
        e.couponCode = request.couponCode();
        e.status = "PENDING";
        e.createdAt = Instant.now();
        return e;
    }

    void markPaid(String paymentId) {
        this.status = "PAID";
        this.paymentId = paymentId;
    }

    void markFailed() {
        this.status = "FAILED";
    }

    public Long getId() {
        return id;
    }

    public Long getCustomerId() {
        return customerId;
    }

    public BigDecimal getAmount() {
        return amount;
    }

    public String getCouponCode() {
        return couponCode;
    }

    public String getStatus() {
        return status;
    }

    public String getPaymentId() {
        return paymentId;
    }
}
