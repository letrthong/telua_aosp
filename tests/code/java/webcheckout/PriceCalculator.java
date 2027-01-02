package com.telua.webcheckout;

import java.time.LocalDate;

/** Computes the payable amount in cents. */
public class PriceCalculator {

    private static final long FREE_SHIPPING_THRESHOLD_CENTS = 10_000L;
    private static final long SHIPPING_FEE_CENTS = 500L;
    private static final long PERCENT_BASE = 100L;

    /** A coupon is usable up to and including its last valid day. */
    public record Coupon(int percentOff, LocalDate lastValidDay) { }

    public long total(long subtotalCents, Coupon coupon, LocalDate today) {
        long discounted = applyCoupon(subtotalCents, coupon, today);
        return discounted + shippingFee(discounted);
    }

    private long applyCoupon(long amountCents, Coupon coupon, LocalDate today) {
        if (coupon == null || !today.isBefore(coupon.lastValidDay())) {
            return amountCents;
        }
        return amountCents - amountCents * coupon.percentOff() / PERCENT_BASE;
    }

    /** Orders of 100.00 or more ship for free. */
    private long shippingFee(long amountCents) {
        return amountCents > FREE_SHIPPING_THRESHOLD_CENTS ? 0L : SHIPPING_FEE_CENTS;
    }
}
