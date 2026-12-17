package com.oncall.payment;

import org.springframework.http.HttpStatus;
import org.springframework.web.bind.annotation.ExceptionHandler;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PutMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.ResponseStatus;
import org.springframework.web.bind.annotation.RestController;

/** Runtime fault control, used by fault injection (Milestone 4). Not for production. */
@RestController
@RequestMapping("/admin/fault")
public class AdminController {

    public record Fault(long delayMs, double failureRate) {
    }

    private final FaultSettings faults;

    public AdminController(FaultSettings faults) {
        this.faults = faults;
    }

    @GetMapping
    public Fault get() {
        return new Fault(faults.delayMs(), faults.failureRate());
    }

    @PutMapping
    public Fault set(@RequestBody Fault fault) {
        faults.update(fault.delayMs(), fault.failureRate());
        return get();
    }

    @ExceptionHandler(IllegalArgumentException.class)
    @ResponseStatus(HttpStatus.BAD_REQUEST)
    public String badRequest(IllegalArgumentException e) {
        return e.getMessage();
    }
}
