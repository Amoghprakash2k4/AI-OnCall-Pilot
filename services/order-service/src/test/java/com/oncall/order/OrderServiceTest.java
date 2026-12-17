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
    private final OrderService service = new OrderService(repository, payments);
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
    void failedAndRethrownWhenPaymentFails() {
        when(payments.charge(any(), any())).thenThrow(new DownstreamException(
                "payment-service", HttpStatus.GATEWAY_TIMEOUT, "Timed out calling payment-service"));

        assertThrows(DownstreamException.class, () -> service.create(request));

        ArgumentCaptor<OrderEntity> saved = ArgumentCaptor.forClass(OrderEntity.class);
        verify(repository, times(2)).save(saved.capture());
        assertEquals("FAILED", saved.getValue().getStatus());
    }
}
