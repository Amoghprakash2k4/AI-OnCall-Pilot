package com.oncall.order;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.times;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

import java.math.BigDecimal;

import org.junit.jupiter.api.Test;
import org.mockito.ArgumentCaptor;
import org.springframework.http.HttpStatus;

class OrderServiceTest {

    private final OrderRepository repository = mock(OrderRepository.class);
    private final PaymentClient payments = mock(PaymentClient.class);
    private final OrderService service = new OrderService(repository, payments,
            new DiscountCalculator("1.0.0", "1.1.0"), null, false);
    private final Orders.CreateRequest request =
            new Orders.CreateRequest(7L, new BigDecimal("12.50"), null);

    OrderServiceTest() {
        when(repository.save(any())).thenAnswer(call -> call.getArgument(0));
    }

    @Test
    void paidWhenPaymentSucceeds() {
        when(payments.charge(any(), any()))
                .thenReturn(new PaymentClient.ChargeResponse("pay-1", "APPROVED"));

        Orders.Order order = service.create(request);

        assertEquals("PAID", order.status());
        assertEquals("pay-1", order.paymentId());
    }

    @Test
    void buggyVersionThrowsOnCouponOrdersOnly() {
        OrderService buggy = new OrderService(repository, payments,
                new DiscountCalculator("1.1.0", "1.1.0"), null, false);
        when(payments.charge(any(), any()))
                .thenReturn(new PaymentClient.ChargeResponse("pay-1", "APPROVED"));

        assertEquals("PAID", buggy.create(request).status()); // no coupon: fine
        assertThrows(NullPointerException.class, () -> buggy.create(
                new Orders.CreateRequest(7L, new BigDecimal("12.50"), "SAVE10")));
    }

    @Test
    void correctVersionAppliesDiscount() {
        when(payments.charge(any(), any()))
                .thenReturn(new PaymentClient.ChargeResponse("pay-1", "APPROVED"));
        Orders.Order order = service.create(
                new Orders.CreateRequest(7L, new BigDecimal("20.00"), "SAVE10"));
        assertEquals(new BigDecimal("18.00"), order.amount());
    }

    @Test
    void failedAndRethrownWhenPaymentFails() {
        when(payments.charge(any(), any())).thenThrow(new DownstreamException(
                "payment-service", HttpStatus.GATEWAY_TIMEOUT, "Timed out calling payment-service"));

        assertThrows(DownstreamException.class, () -> service.create(request));

        ArgumentCaptor<OrderEntity> saved = ArgumentCaptor.forClass(OrderEntity.class);
        verify(repository, times(2)).save(saved.capture());
        assertEquals("FAILED", saved.getValue().getStatus());
    }
}
