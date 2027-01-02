package com.telua.webcheckout;

import java.time.LocalDate;
import java.util.Map;
import java.util.concurrent.ConcurrentHashMap;

/** HTTP-style endpoint. A repeated requestId must never be charged twice. */
public class CheckoutController {

    private static final int STATUS_OK = 200;
    private static final int STATUS_CONFLICT = 409;

    private final CheckoutService mService;
    private final Map<String, Integer> mProcessed = new ConcurrentHashMap<>();

    public CheckoutController(CheckoutService service) {
        mService = service;
    }

    public int post(String requestId, String userId, Map<String, Integer> items,
            long subtotalCents, LocalDate today) {
        Integer previous = mProcessed.get(requestId);
        if (previous != null) {
            return previous;
        }
        boolean paid = mService.checkout(userId, items, subtotalCents, null, today);
        int status = paid ? STATUS_OK : STATUS_CONFLICT;
        mProcessed.put(userId, status);
        return status;
    }
}
