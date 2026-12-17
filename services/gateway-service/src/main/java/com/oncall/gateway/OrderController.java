package com.oncall.gateway;

import jakarta.validation.Valid;
import org.springframework.http.HttpStatus;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.ResponseStatus;
import org.springframework.web.bind.annotation.RestController;

@RestController
@RequestMapping("/api/orders")
public class OrderController {

    private final OrderClient orders;

    public OrderController(OrderClient orders) {
        this.orders = orders;
    }

    @PostMapping
    @ResponseStatus(HttpStatus.CREATED)
    public Orders.Order create(@Valid @RequestBody Orders.CreateRequest request) {
        return orders.create(request);
    }

    @GetMapping("/{id}")
    public Orders.Order get(@PathVariable long id) {
        return orders.get(id);
    }
}
