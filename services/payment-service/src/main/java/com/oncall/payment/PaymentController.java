package com.oncall.payment;

import java.math.BigDecimal;
import java.util.UUID;

import jakarta.validation.Valid;
import jakarta.validation.constraints.NotNull;
import jakarta.validation.constraints.Positive;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.http.HttpStatus;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RestController;
import org.springframework.web.server.ResponseStatusException;

@RestController
public class PaymentController {

    private static final Logger log = LoggerFactory.getLogger(PaymentController.class);

    public record ChargeRequest(@NotNull Long orderId, @NotNull @Positive BigDecimal amount) {
    }

    public record ChargeResponse(String paymentId, String status) {
    }

    private final FaultSettings faults;

    public PaymentController(FaultSettings faults) {
        this.faults = faults;
    }

    @PostMapping("/charge")
    public ChargeResponse charge(@Valid @RequestBody ChargeRequest request)
            throws InterruptedException {
        long start = System.nanoTime();
        Thread.sleep(faults.delayMs()); // simulated processing time
        long took = (System.nanoTime() - start) / 1_000_000;
        if (faults.shouldFail()) {
            log.error("Payment processor error for orderId={} amount={} after {}ms",
                    request.orderId(), request.amount(), took);
            throw new ResponseStatusException(HttpStatus.INTERNAL_SERVER_ERROR,
                    "payment processor error");
        }
        log.info("charge ok orderId={} amount={} in {}ms", request.orderId(), request.amount(),
                took);
        return new ChargeResponse(UUID.randomUUID().toString(), "APPROVED");
    }
}
