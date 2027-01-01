package com.telua.weborder;

/**
 * Persistence contract for storing and querying orders in the database.
 */
public interface OrderRepository {

    String saveOrder(String userId, String sku, int quantity);

    String findOrderById(String orderId);

    boolean deleteOrder(String orderId);
}
