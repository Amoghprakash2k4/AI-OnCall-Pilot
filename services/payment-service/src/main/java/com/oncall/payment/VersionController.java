package com.oncall.payment;

import java.util.Map;

import org.springframework.beans.factory.annotation.Value;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.RestController;

/** GET /version: which build is running. The agent compares this with the deploy log. */
@RestController
public class VersionController {

    private final String service;
    private final String version;

    public VersionController(@Value("${spring.application.name}") String service,
                             @Value("${app.version}") String version) {
        this.service = service;
        this.version = version;
    }

    @GetMapping("/version")
    public Map<String, String> version() {
        return Map.of("service", service, "version", version);
    }
}
