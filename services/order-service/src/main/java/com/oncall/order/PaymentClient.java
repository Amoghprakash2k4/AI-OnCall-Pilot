package com.oncall.order;

import java.math.BigDecimal;
import java.net.SocketTimeoutException;
import java.time.Duration;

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
 * HTTP client for payment-service: connect timeout 1s, read timeout PAYMENT_TIMEOUT_MS,
 * circuit breaker "payment-service" (see application.yml).
 */
@Component
public class PaymentClient {

    private static final Logger log = LoggerFactory.getLogger(PaymentClient.class);
    private static final String DEPENDENCY = "payment-service";

    public record ChargeRequest(Long orderId, BigDecimal amount) {
    }

    public record ChargeResponse(String paymentId, String status) {
    }

    private final RestClient http;
    private final long timeoutMs;

    public PaymentClient(RestClient.Builder builder,
                         @Value("${app.payment-service.url}") String baseUrl,
                         @Value("${app.payment-service.timeout-ms}") long timeoutMs) {
        SimpleClientHttpRequestFactory factory = new SimpleClientHttpRequestFactory();
        factory.setConnectTimeout(Duration.ofSeconds(1));
        factory.setReadTimeout(Duration.ofMillis(timeoutMs));
        this.http = builder.baseUrl(baseUrl).requestFactory(factory).build();
        this.timeoutMs = timeoutMs;
    }

    @CircuitBreaker(name = DEPENDENCY)
    public ChargeResponse charge(Long orderId, BigDecimal amount) {
        long start = System.nanoTime();
        try {
            ChargeResponse response = http.post().uri("/charge")
                    .body(new ChargeRequest(orderId, amount))
                    .retrieve().body(ChargeResponse.class);
            log.info("POST /charge orderId={} -> 2xx from {} in {}ms", orderId, DEPENDENCY,
                    millisSince(start));
            return response;
        } catch (HttpClientErrorException e) {
            throw new ResponseStatusException(e.getStatusCode(), e.getStatusText());
        } catch (HttpServerErrorException e) {
            log.error("POST /charge orderId={} -> {} from {} in {}ms", orderId,
                    e.getStatusCode().value(), DEPENDENCY, millisSince(start));
            throw new DownstreamException(DEPENDENCY, HttpStatus.BAD_GATEWAY,
                    DEPENDENCY + " returned " + e.getStatusCode().value());
        } catch (ResourceAccessException e) {
            boolean timedOut = e.getCause() instanceof SocketTimeoutException;
            if (timedOut) {
                // getCause().getMessage() says which timeout: "Connect timed out" (1s,
                // host unreachable) vs "Read timed out" (connected, but no answer in time)
                log.error("POST /charge orderId={} to {} failed after {}ms: {} (read timeout {}ms)",
                        orderId, DEPENDENCY, millisSince(start), e.getCause().getMessage(),
                        timeoutMs);
            } else {
                log.error("POST /charge orderId={} could not reach {}: {}", orderId, DEPENDENCY,
                        e.getMessage());
            }
            throw new DownstreamException(DEPENDENCY,
                    timedOut ? HttpStatus.GATEWAY_TIMEOUT : HttpStatus.SERVICE_UNAVAILABLE,
                    (timedOut ? "Timed out calling " : "Could not reach ") + DEPENDENCY);
        }
    }

    private static long millisSince(long startNanos) {
        return (System.nanoTime() - startNanos) / 1_000_000;
    }
}
