package com.oncall.order;

import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.http.HttpStatus;
import org.springframework.stereotype.Service;
import org.springframework.transaction.support.TransactionTemplate;
import org.springframework.web.server.ResponseStatusException;

/**
 * Order flow: save PENDING -> charge via payment-service -> save PAID (or FAILED).
 *
 * No @Transactional around the whole method on purpose: holding a DB connection while
 * waiting for payment-service would let a slow payment-service exhaust the DB pool.
 * Each save() is its own short transaction.
 *
 * FAULT INJECTION (db_pool_exhaustion scenario): HOLD_DB_CONNECTION_DURING_PAYMENT=true
 * wraps the whole flow in one transaction, so a pool connection IS held during the
 * payment call. With a small pool (DB_POOL_SIZE=1) requests queue for connections.
 */
@Service
public class OrderService {

    private static final Logger log = LoggerFactory.getLogger(OrderService.class);

    private final OrderRepository repository;
    private final PaymentClient payments;
    private final DiscountCalculator discounts;
    private final TransactionTemplate transactions;
    private final boolean holdConnectionDuringPayment;

    public OrderService(OrderRepository repository, PaymentClient payments,
                        DiscountCalculator discounts, TransactionTemplate transactions,
                        @Value("${app.db.hold-connection-during-payment:false}")
                        boolean holdConnectionDuringPayment) {
        this.repository = repository;
        this.payments = payments;
        this.discounts = discounts;
        this.transactions = transactions;
        this.holdConnectionDuringPayment = holdConnectionDuringPayment;
    }

    public Orders.Order create(Orders.CreateRequest request) {
        if (holdConnectionDuringPayment) {
            return transactions.execute(status -> doCreate(request));
        }
        return doCreate(request);
    }

    private Orders.Order doCreate(Orders.CreateRequest request) {
        long start = System.nanoTime();
        Orders.CreateRequest priced = new Orders.CreateRequest(request.customerId(),
                discounts.applyCoupon(request.amount(), request.couponCode()),
                request.couponCode());
        OrderEntity order = repository.save(OrderEntity.pending(priced));
        try {
            PaymentClient.ChargeResponse charge = payments.charge(order.getId(), order.getAmount());
            order.markPaid(charge.paymentId());
        } catch (RuntimeException e) {
            order.markFailed();
            repository.save(order);
            log.error("Failed to create order id={} customerId={}: {}", order.getId(),
                    request.customerId(), e.getMessage());
            throw e;
        }
        repository.save(order);
        log.info("POST /orders id={} customerId={} completed in {}ms", order.getId(),
                request.customerId(), (System.nanoTime() - start) / 1_000_000);
        return Orders.Order.from(order);
    }

    public Orders.Order get(long id) {
        return repository.findById(id).map(Orders.Order::from)
                .orElseThrow(() -> new ResponseStatusException(HttpStatus.NOT_FOUND,
                        "order " + id + " not found"));
    }
}
