package com.oncall.order;

import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.http.HttpStatus;
import org.springframework.stereotype.Service;
import org.springframework.web.server.ResponseStatusException;

/**
 * Order flow: save PENDING -> charge via payment-service -> save PAID (or FAILED).
 *
 * No @Transactional around the whole method on purpose: holding a DB connection while
 * waiting for payment-service would let a slow payment-service exhaust the DB pool.
 * Each save() is its own short transaction.
 */
@Service
public class OrderService {

    private static final Logger log = LoggerFactory.getLogger(OrderService.class);

    private final OrderRepository repository;
    private final PaymentClient payments;

    public OrderService(OrderRepository repository, PaymentClient payments) {
        this.repository = repository;
        this.payments = payments;
    }

    public Orders.Order create(Orders.CreateRequest request) {
        long start = System.nanoTime();
        OrderEntity order = repository.save(OrderEntity.pending(request));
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
