package com.telua.weborder;

/**
 * Core business logic service orchestrating validation and DB persistence.
 */
public class OrderService {

    private final OrderValidator mValidator;
    private final OrderRepository mRepository;

    public OrderService(OrderValidator validator, OrderRepository repository) {
        this.mValidator = validator;
        this.mRepository = repository;
    }

    public String createOrder(String userId, String sku, int quantity) {
        if (!mValidator.validateInput(userId, sku, quantity)) {
            throw new IllegalArgumentException("Invalid order input");
        }
        if (!mValidator.checkInventoryLimit(sku, quantity)) {
            throw new IllegalStateException("Inventory limit exceeded");
        }
        return mRepository.saveOrder(userId, sku, quantity);
    }

    public boolean cancelOrder(String orderId) {
        String existing = mRepository.findOrderById(orderId);
        if (existing == null) {
            return false;
        }
        return mRepository.deleteOrder(orderId);
    }
}
