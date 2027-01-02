package com.telua.webcheckout;

import java.time.LocalDate;
import java.util.Map;

/** Orchestrates stock reservation, pricing and payment. */
public class CheckoutService {

    /** External payment provider. */
    public interface PaymentGateway {
        boolean charge(String userId, long amountCents);
    }

    private final InventoryService mInventory;
    private final PriceCalculator mCalculator;
    private final PaymentGateway mGateway;

    public CheckoutService(InventoryService inventory, PriceCalculator calculator,
            PaymentGateway gateway) {
        mInventory = inventory;
        mCalculator = calculator;
        mGateway = gateway;
    }

    public boolean checkout(String userId, Map<String, Integer> items, long subtotalCents,
            PriceCalculator.Coupon coupon, LocalDate today) {
        if (!mInventory.reserveAll(items)) {
            return false;
        }
        long amount = mCalculator.total(subtotalCents, coupon, today);
        return mGateway.charge(userId, amount);
    }
}
