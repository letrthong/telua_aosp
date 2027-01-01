package com.telua.weborder;

/**
 * Abstract base controller providing request authentication and JSON response helpers.
 */
public abstract class BaseController {

    protected boolean authenticateRequest(String authToken) {
        return authToken != null && authToken.startsWith("Bearer ");
    }

    protected String buildJsonResponse(int statusCode, String payload) {
        return "{\"status\":" + statusCode + ",\"data\":\"" + payload + "\"}";
    }
}
