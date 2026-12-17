package com.oncall.gateway;

import org.springframework.http.HttpStatus;

/** A call to another service failed (5xx, timeout or connection refused). */
public class DownstreamException extends RuntimeException {

    private final String dependency;
    private final HttpStatus status;

    public DownstreamException(String dependency, HttpStatus status, String message) {
        super(message);
        this.dependency = dependency;
        this.status = status;
    }

    public String dependency() {
        return dependency;
    }

    /** The status THIS service returns: 502 bad reply, 503 unreachable, 504 timed out. */
    public HttpStatus status() {
        return status;
    }
}
