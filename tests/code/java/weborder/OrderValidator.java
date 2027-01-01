package com.telua.weborder;

/**
 * Business rule validator for incoming order requests.
 */
public class OrderValidator {

    private static final int MAX_QUANTITY_PER_ORDER = 50;

    public boolean validateInput(String userId, String sku, int quantity) {
        if (userId == null || userId.isEmpty()) {
            return false;
        }
        if (sku == null || sku.isEmpty()) {
            return false;
        }
        return quantity > 0;
    }

    public boolean checkInventoryLimit(String sku, int quantity) {
        if (quantity > MAX_QUANTITY_PER_ORDER) {
            return false;
        }
        return !sku.startsWith("OUT_OF_STOCK_");
    }
}
