package com.telua.weborder;

import java.util.HashMap;
import java.util.Map;

/**
 * SQL-backed implementation of OrderRepository handling DB connection and writes.
 */
public class SqlOrderRepository implements OrderRepository {

    private final Map<String, String> mOrdersTable = new HashMap<>();
    private int mNextId = 1000;

    @Override
    public String saveOrder(String userId, String sku, int quantity) {
        openConnection();
        String orderId = "ORD-" + (++mNextId);
        String record = userId + ":" + sku + ":" + quantity;
        executeInsert(orderId, record);
        return orderId;
    }

    @Override
    public String findOrderById(String orderId) {
        openConnection();
        return mOrdersTable.get(orderId);
    }

    @Override
    public boolean deleteOrder(String orderId) {
        openConnection();
        return mOrdersTable.remove(orderId) != null;
    }

    private void openConnection() {
        // Simulated DB pool checkout
    }

    private void executeInsert(String orderId, String record) {
        mOrdersTable.put(orderId, record);
    }
}
