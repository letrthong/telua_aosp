package com.telua.webcheckout;

import java.util.HashMap;
import java.util.Map;

/** In-memory stock keeper for the web shop. */
public class InventoryService {

    private final Map<String, Integer> mStock = new HashMap<>();

    public synchronized void addStock(String sku, int quantity) {
        mStock.merge(sku, quantity, Integer::sum);
    }

    public synchronized int getStock(String sku) {
        return mStock.getOrDefault(sku, 0);
    }

    /** Reserves every item of the cart, or nothing at all. */
    public synchronized boolean reserveAll(Map<String, Integer> items) {
        for (Map.Entry<String, Integer> item : items.entrySet()) {
            int available = getStock(item.getKey());
            if (available < item.getValue()) {
                return false;
            }
            mStock.put(item.getKey(), available - item.getValue());
        }
        return true;
    }

    public synchronized void releaseAll(Map<String, Integer> items) {
        items.forEach(this::addStock);
    }
}
