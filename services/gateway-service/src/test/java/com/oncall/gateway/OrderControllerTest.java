package com.oncall.gateway;

import static org.mockito.ArgumentMatchers.any;
import static org.mockito.Mockito.when;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.post;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.jsonPath;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

import java.math.BigDecimal;

import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.autoconfigure.web.servlet.WebMvcTest;
import org.springframework.http.HttpStatus;
import org.springframework.http.MediaType;
import org.springframework.test.context.bean.override.mockito.MockitoBean;
import org.springframework.test.web.servlet.MockMvc;

/** Web layer only: controller + error handler + validation, with OrderClient mocked. */
@WebMvcTest
class OrderControllerTest {

    @Autowired
    private MockMvc mvc;

    @MockitoBean
    private OrderClient orders;

    @Test
    void createsOrder() throws Exception {
        when(orders.create(any())).thenReturn(new Orders.Order(1L, 7L, new BigDecimal("12.50"),
                null, "PAID", "pay-1"));

        mvc.perform(post("/api/orders").contentType(MediaType.APPLICATION_JSON)
                        .content("{\"customerId\": 7, \"amount\": 12.50}"))
                .andExpect(status().isCreated())
                .andExpect(jsonPath("$.status").value("PAID"));
    }

    @Test
    void rejectsInvalidRequest() throws Exception {
        mvc.perform(post("/api/orders").contentType(MediaType.APPLICATION_JSON)
                        .content("{\"customerId\": 7, \"amount\": -1}"))
                .andExpect(status().isBadRequest());
    }

    @Test
    void downstreamTimeoutBecomes504WithDependencyName() throws Exception {
        when(orders.create(any())).thenThrow(new DownstreamException("order-service",
                HttpStatus.GATEWAY_TIMEOUT, "Timed out calling order-service"));

        mvc.perform(post("/api/orders").contentType(MediaType.APPLICATION_JSON)
                        .content("{\"customerId\": 7, \"amount\": 12.50}"))
                .andExpect(status().isGatewayTimeout())
                .andExpect(jsonPath("$.dependency").value("order-service"));
    }

    @Test
    void versionEndpoint() throws Exception {
        mvc.perform(get("/version"))
                .andExpect(status().isOk())
                .andExpect(jsonPath("$.service").value("gateway-service"));
    }
}
