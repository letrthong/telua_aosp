package com.telua.weborder;

/**
 * REST API controller handling order creation and cancellation endpoints.
 */
public class OrderApiController extends BaseController {

    private final OrderService mOrderService;

    public OrderApiController(OrderService orderService) {
        this.mOrderService = orderService;
    }

    public String handleCreateOrder(String authToken, String userId, String sku, int quantity) {
        if (!authenticateRequest(authToken)) {
            return buildJsonResponse(401, "unauthorized");
        }
        String orderId = mOrderService.createOrder(userId, sku, quantity);
        return buildJsonResponse(201, orderId);
    }

    public String handleCancelOrder(String authToken, String orderId) {
        if (!authenticateRequest(authToken)) {
            return buildJsonResponse(401, "unauthorized");
        }
        boolean cancelled = mOrderService.cancelOrder(orderId);
        return buildJsonResponse(cancelled ? 200 : 404, orderId);
    }
}
