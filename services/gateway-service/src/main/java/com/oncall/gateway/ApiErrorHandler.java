package com.oncall.gateway;

import io.github.resilience4j.circuitbreaker.CallNotPermittedException;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.http.HttpStatus;
import org.springframework.http.ProblemDetail;
import org.springframework.web.bind.annotation.ExceptionHandler;
import org.springframework.web.bind.annotation.RestControllerAdvice;

/** Turns downstream failures into clean HTTP errors (RFC 7807 problem+json). */
@RestControllerAdvice
public class ApiErrorHandler {

    private static final Logger log = LoggerFactory.getLogger(ApiErrorHandler.class);

    @ExceptionHandler(DownstreamException.class)
    public ProblemDetail downstream(DownstreamException e) {
        ProblemDetail problem = ProblemDetail.forStatusAndDetail(e.status(), e.getMessage());
        problem.setProperty("dependency", e.dependency());
        return problem;
    }

    /** Thrown by Resilience4j when the circuit breaker is OPEN: we fail fast, no call made. */
    @ExceptionHandler(CallNotPermittedException.class)
    public ProblemDetail circuitOpen(CallNotPermittedException e) {
        log.error("CallNotPermittedException: {}", e.getMessage());
        return ProblemDetail.forStatusAndDetail(HttpStatus.SERVICE_UNAVAILABLE, e.getMessage());
    }
}
