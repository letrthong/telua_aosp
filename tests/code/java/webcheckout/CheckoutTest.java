package com.telua.webcheckout;

import java.time.LocalDate;
import java.util.LinkedHashMap;
import java.util.Map;
import java.util.concurrent.atomic.AtomicInteger;

/** Dependency-free test runner. Exit code 1 when any test fails. */
public final class CheckoutTest {

    private static final LocalDate TODAY = LocalDate.of(2027, 1, 2);
    private static int sPassed;
    private static int sFailed;

    public static void main(String[] args) {
        run("normal total adds shipping", CheckoutTest::totalAddsShipping);
        run("order of exactly 100.00 ships free", CheckoutTest::freeShippingAtThreshold);
        run("coupon works on its last valid day", CheckoutTest::couponOnLastDay);
        run("failed reservation keeps all stock", CheckoutTest::reservationIsAllOrNothing);
        run("declined payment releases stock", CheckoutTest::declinedPaymentReleasesStock);
        run("repeated requestId charges once", CheckoutTest::repeatedRequestChargesOnce);
        System.out.println("passed=" + sPassed + " failed=" + sFailed);
        System.exit(sFailed == 0 ? 0 : 1);
    }

    private static void totalAddsShipping() {
        check(5_500L, new PriceCalculator().total(5_000L, null, TODAY));
    }

    private static void freeShippingAtThreshold() {
        check(10_000L, new PriceCalculator().total(10_000L, null, TODAY));
    }

    private static void couponOnLastDay() {
        PriceCalculator.Coupon coupon = new PriceCalculator.Coupon(10, TODAY);
        check(5_000L - 500L + 500L, new PriceCalculator().total(5_000L, coupon, TODAY));
    }

    private static void reservationIsAllOrNothing() {
        InventoryService inventory = stock("book", 5);
        Map<String, Integer> items = new LinkedHashMap<>();
        items.put("book", 2);
        items.put("pen", 1);
        check(false, inventory.reserveAll(items));
        check(5, inventory.getStock("book"));
    }

    private static void declinedPaymentReleasesStock() {
        InventoryService inventory = stock("book", 5);
        CheckoutService service = new CheckoutService(inventory, new PriceCalculator(),
                (user, amount) -> false);
        check(false, service.checkout("u1", Map.of("book", 2), 2_000L, null, TODAY));
        check(5, inventory.getStock("book"));
    }

    private static void repeatedRequestChargesOnce() {
        AtomicInteger charges = new AtomicInteger();
        CheckoutService service = new CheckoutService(stock("book", 5), new PriceCalculator(),
                (user, amount) -> charges.incrementAndGet() > 0);
        CheckoutController controller = new CheckoutController(service);
        controller.post("req-1", "u1", Map.of("book", 1), 1_000L, TODAY);
        controller.post("req-1", "u1", Map.of("book", 1), 1_000L, TODAY);
        check(1, charges.get());
    }

    private static InventoryService stock(String sku, int quantity) {
        InventoryService inventory = new InventoryService();
        inventory.addStock(sku, quantity);
        return inventory;
    }

    private static void check(Object expected, Object actual) {
        if (!expected.equals(actual)) {
            throw new AssertionError("expected " + expected + " but was " + actual);
        }
    }

    private static void run(String name, Runnable test) {
        try {
            test.run();
            sPassed++;
            System.out.println("PASS  " + name);
        } catch (AssertionError | RuntimeException e) {
            sFailed++;
            System.out.println("FAIL  " + name + " -> " + e.getMessage());
        }
    }
}
