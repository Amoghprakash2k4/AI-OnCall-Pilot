package com.oncall.gateway;

import java.net.SocketTimeoutException;
import java.time.Duration;
import java.util.function.Supplier;

import io.github.resilience4j.circuitbreaker.annotation.CircuitBreaker;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.http.HttpStatus;
import org.springframework.http.client.SimpleClientHttpRequestFactory;
import org.springframework.stereotype.Component;
import org.springframework.web.client.HttpClientErrorException;
import org.springframework.web.client.HttpServerErrorException;
import org.springframework.web.client.ResourceAccessException;
import org.springframework.web.client.RestClient;
import org.springframework.web.server.ResponseStatusException;

/**
 * HTTP client for order-service.
 *
 * Timeouts: connect 1s, read ORDER_TIMEOUT_MS. A call that hangs ties up a Tomcat
 * thread, so every outbound call needs a timeout.
 * Circuit breaker "order-service": if too many recent calls failed, it opens and calls fail
 * immediately (503) for a while instead of waiting on a broken dependency.
 */
@Component
public class OrderClient {

    private static final Logger log = LoggerFactory.getLogger(OrderClient.class);
    private static final String DEPENDENCY = "order-service";

    private final RestClient http;

    public OrderClient(RestClient.Builder builder,
                       @Value("${app.order-service.url}") String baseUrl,
                       @Value("${app.order-service.timeout-ms}") long timeoutMs) {
        SimpleClientHttpRequestFactory factory = new SimpleClientHttpRequestFactory();
        factory.setConnectTimeout(Duration.ofSeconds(1));
        factory.setReadTimeout(Duration.ofMillis(timeoutMs));
        this.http = builder.baseUrl(baseUrl).requestFactory(factory).build();
    }

    @CircuitBreaker(name = DEPENDENCY)
    public Orders.Order create(Orders.CreateRequest request) {
        return call("POST /orders", () -> http.post().uri("/orders").body(request)
                .retrieve().body(Orders.Order.class));
    }

    @CircuitBreaker(name = DEPENDENCY)
    public Orders.Order get(long id) {
        return call("GET /orders/" + id, () -> http.get().uri("/orders/{id}", id)
                .retrieve().body(Orders.Order.class));
    }

    private <T> T call(String what, Supplier<T> request) {
        long start = System.nanoTime();
        try {
            T result = request.get();
            log.info("{} -> 2xx from {} in {}ms", what, DEPENDENCY, millisSince(start));
            return result;
        } catch (HttpClientErrorException e) {
            // 4xx = the caller's mistake (e.g. unknown id): pass it through. It is
            // configured as ignored, so it does not count against the circuit breaker.
            throw new ResponseStatusException(e.getStatusCode(), e.getStatusText());
        } catch (HttpServerErrorException e) {
            log.error("{} -> {} from {} in {}ms", what, e.getStatusCode().value(), DEPENDENCY,
                    millisSince(start));
            throw new DownstreamException(DEPENDENCY, HttpStatus.BAD_GATEWAY,
                    DEPENDENCY + " returned " + e.getStatusCode().value());
        } catch (ResourceAccessException e) {
            boolean timedOut = e.getCause() instanceof SocketTimeoutException;
            log.error("{} to {} failed after {}ms: {}", what, DEPENDENCY, millisSince(start),
                    timedOut ? e.getCause().getMessage() : e.getMessage());
            throw new DownstreamException(DEPENDENCY,
                    timedOut ? HttpStatus.GATEWAY_TIMEOUT : HttpStatus.SERVICE_UNAVAILABLE,
                    (timedOut ? "Timed out calling " : "Could not reach ") + DEPENDENCY);
        }
    }

    private static long millisSince(long startNanos) {
        return (System.nanoTime() - startNanos) / 1_000_000;
    }
}
