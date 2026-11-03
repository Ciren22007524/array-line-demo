import com.sun.net.httpserver.HttpExchange;
import com.sun.net.httpserver.HttpServer;
import java.io.IOException;
import java.net.InetSocketAddress;
import java.net.URLDecoder;
import java.nio.charset.StandardCharsets;
import java.time.Instant;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.Executors;

/** In-memory MES demo. Restarting the process clears all production test data. */
public class MesServer {
    private static final int MAX_BODY = 65_536;
    private static final Store STORE = new Store();

    public static void main(String[] args) throws IOException {
        var server = HttpServer.create(new InetSocketAddress(8081), 0);
        server.setExecutor(Executors.newVirtualThreadPerTaskExecutor());
        server.createContext("/", exchange -> {
            try (exchange) {
                try {
                    dispatch(exchange);
                } catch (ApiError error) {
                    respond(exchange, error.status, Map.of("error", error.code, "message", error.getMessage()));
                } catch (Exception error) {
                    System.err.println("MES request failed: " + error.getClass().getSimpleName());
                    respond(exchange, 500, Map.of("error", "internal_error"));
                }
            }
        });
        Runtime.getRuntime().addShutdownHook(new Thread(() -> server.stop(1)));
        server.start();
        System.out.println("MES listening on port 8081 (in-memory demo)");
    }

    private static void dispatch(HttpExchange exchange) throws IOException {
        String path = exchange.getRequestURI().getPath();
        if (path.equals("/health")) {
            method(exchange, "GET");
            respond(exchange, 200, Map.of("service", "mes", "status", "up"));
            return;
        }
        if (path.equals("/lots")) {
            method(exchange, "GET", "POST");
            if (exchange.getRequestMethod().equals("GET")) {
                respond(exchange, 200, Map.of("lots", STORE.list()));
            } else {
                var form = form(exchange, Set.of("lotId", "waferIds", "route", "actor"));
                var lot = STORE.create(identifier(required(form, "lotId")),
                        identifiers(required(form, "waferIds"), 100),
                        identifiers(required(form, "route"), 50), required(form, "actor"));
                exchange.getResponseHeaders().set("Location", "/lots/" + lot.get("lotId"));
                respond(exchange, 201, lot);
            }
            return;
        }
        String[] parts = path.split("/", -1);
        if (parts.length >= 3 && parts[1].equals("lots")) {
            String lotId = identifier(parts[2]);
            if (parts.length == 3) {
                method(exchange, "GET");
                respond(exchange, 200, STORE.get(lotId));
                return;
            }
            if (parts.length == 4 && Set.of("pass", "hold", "release").contains(parts[3])) {
                method(exchange, "POST");
                String action = parts[3];
                var form = form(exchange, action.equals("pass")
                        ? Set.of("stationId", "actor") : Set.of("reason", "actor"));
                String actor = required(form, "actor");
                String detail = required(form, action.equals("pass") ? "stationId" : "reason");
                respond(exchange, 200, STORE.act(lotId, action, actor, detail));
                return;
            }
        }
        throw new ApiError(404, "not_found", "Unknown endpoint");
    }

    private static void method(HttpExchange exchange, String... allowed) {
        if (!Arrays.asList(allowed).contains(exchange.getRequestMethod())) {
            exchange.getResponseHeaders().set("Allow", String.join(", ", allowed));
            throw new ApiError(405, "method_not_allowed", "Unsupported HTTP method");
        }
    }

    private static Map<String, String> form(HttpExchange exchange, Set<String> allowed) throws IOException {
        String contentType = exchange.getRequestHeaders().getFirst("Content-Type");
        if (contentType == null || !contentType.split(";", 2)[0].trim()
                .equalsIgnoreCase("application/x-www-form-urlencoded")) {
            throw new ApiError(415, "unsupported_media_type", "Use application/x-www-form-urlencoded");
        }
        byte[] bytes = exchange.getRequestBody().readNBytes(MAX_BODY + 1);
        if (bytes.length > MAX_BODY) {
            throw new ApiError(413, "body_too_large", "Request body exceeds 64 KiB");
        }
        var fields = new LinkedHashMap<String, String>();
        try {
            for (String pair : new String(bytes, StandardCharsets.UTF_8).split("&")) {
                if (pair.isEmpty()) continue;
                String[] entry = pair.split("=", 2);
                String key = URLDecoder.decode(entry[0], StandardCharsets.UTF_8);
                String value = entry.length == 2 ? URLDecoder.decode(entry[1], StandardCharsets.UTF_8) : "";
                if (!allowed.contains(key) || fields.putIfAbsent(key, value) != null) {
                    throw new ApiError(400, "invalid_request", "Unknown or duplicate field: " + key);
                }
            }
        } catch (IllegalArgumentException error) {
            throw new ApiError(400, "invalid_request", "Invalid form encoding");
        }
        return fields;
    }

    private static String required(Map<String, String> fields, String key) {
        return text(fields.get(key), key.equals("reason") ? 512 : 8192, key);
    }

    private static String text(String value, int max, String field) {
        if (value == null || value.isBlank() || value.length() > max || value.chars().anyMatch(Character::isISOControl)) {
            throw new ApiError(400, "invalid_request", "Invalid or missing " + field);
        }
        return value.trim();
    }

    private static String identifier(String value) {
        if (!value.matches("[A-Za-z0-9][A-Za-z0-9._-]{0,63}")) {
            throw new ApiError(400, "invalid_request", "Identifiers must be 1-64 ASCII letters, digits, dots, underscores or hyphens");
        }
        return value;
    }

    private static List<String> identifiers(String value, int max) {
        var ids = Arrays.stream(value.split(",", -1)).map(String::trim).map(MesServer::identifier).toList();
        if (ids.size() > max || ids.stream().distinct().count() != ids.size()) {
            throw new ApiError(400, "invalid_request", "Too many or duplicate identifiers");
        }
        return ids;
    }

    private static void respond(HttpExchange exchange, int status, Object body) throws IOException {
        byte[] bytes = json(body).getBytes(StandardCharsets.UTF_8);
        exchange.getResponseHeaders().set("Content-Type", "application/json; charset=utf-8");
        exchange.getResponseHeaders().set("Cache-Control", "no-store");
        // HEAD has the same status/headers as the method error, but must never carry a body.
        exchange.sendResponseHeaders(status, exchange.getRequestMethod().equals("HEAD") ? -1 : bytes.length);
        if (!exchange.getRequestMethod().equals("HEAD")) exchange.getResponseBody().write(bytes);
    }

    private static String json(Object value) {
        if (value == null) return "null";
        if (value instanceof Number || value instanceof Boolean) return value.toString();
        if (value instanceof Map<?, ?> map) {
            return "{" + String.join(",", map.entrySet().stream()
                    .map(e -> json(e.getKey().toString()) + ":" + json(e.getValue())).toList()) + "}";
        }
        if (value instanceof List<?> list) {
            return "[" + String.join(",", list.stream().map(MesServer::json).toList()) + "]";
        }
        var out = new StringBuilder("\"");
        for (char c : value.toString().toCharArray()) {
            if (c == '"' || c == '\\') out.append('\\').append(c);
            else if (c < 0x20) out.append(String.format("\\u%04x", (int) c));
            else out.append(c);
        }
        return out.append('"').toString();
    }

    private static class ApiError extends RuntimeException {
        final int status;
        final String code;
        ApiError(int status, String code, String message) {
            super(message);
            this.status = status;
            this.code = code;
        }
    }

    /** All transitions, uniqueness checks and snapshots share one lock. */
    private static class Store {
        private final Map<String, Lot> lots = new LinkedHashMap<>();
        private final Map<String, String> waferOwners = new LinkedHashMap<>();

        synchronized Map<String, Object> create(String id, List<String> wafers, List<String> route, String actor) {
            actor = text(actor, 128, "actor");
            if (lots.containsKey(id)) throw new ApiError(409, "lot_exists", "Lot already exists");
            for (String wafer : wafers) {
                if (waferOwners.containsKey(wafer)) {
                    throw new ApiError(409, "wafer_exists", "Wafer already belongs to a lot: " + wafer);
                }
            }
            var lot = new Lot(id, wafers, route);
            lot.event("CREATE", actor, "", "");
            lots.put(id, lot);
            wafers.forEach(wafer -> waferOwners.put(wafer, id));
            return lot.snapshot();
        }

        synchronized List<Map<String, Object>> list() {
            return lots.values().stream().map(Lot::snapshot).toList();
        }

        synchronized Map<String, Object> get(String id) {
            return find(id).snapshot();
        }

        synchronized Map<String, Object> act(String id, String action, String actor, String detail) {
            actor = text(actor, 128, "actor");
            Lot lot = find(id);
            if (action.equals("pass")) {
                String station = identifier(detail);
                if (lot.held) throw new ApiError(409, "lot_held", "Release the lot before passing a station");
                if (lot.finished()) throw new ApiError(409, "lot_completed", "Lot has completed its route");
                if (!lot.route.get(lot.index).equals(station)) {
                    throw new ApiError(409, "wrong_station", "Expected station: " + lot.route.get(lot.index));
                }
                lot.index++;
                lot.event("PASS", actor, "", station);
            } else if (action.equals("hold")) {
                if (lot.finished()) throw new ApiError(409, "lot_completed", "Completed lot cannot be held");
                if (lot.held) throw new ApiError(409, "already_held", "Lot is already held");
                lot.holdReason = text(detail, 512, "reason");
                lot.held = true;
                lot.event("HOLD", actor, lot.holdReason, "");
            } else {
                if (!lot.held) throw new ApiError(409, "not_held", "Lot is not held");
                String reason = text(detail, 512, "reason");
                lot.held = false;
                lot.holdReason = null;
                lot.event("RELEASE", actor, reason, "");
            }
            return lot.snapshot();
        }

        private Lot find(String id) {
            Lot lot = lots.get(id);
            if (lot == null) throw new ApiError(404, "lot_not_found", "Unknown lot");
            return lot;
        }
    }

    private static class Lot {
        final String id;
        final List<String> wafers;
        final List<String> route;
        final List<Map<String, Object>> history = new ArrayList<>();
        int index;
        boolean held;
        String holdReason;

        Lot(String id, List<String> wafers, List<String> route) {
            this.id = id;
            this.wafers = wafers;
            this.route = route;
        }

        boolean finished() { return index == route.size(); }

        void event(String type, String actor, String reason, String station) {
            history.add(Map.of("sequence", history.size() + 1, "type", type, "actor", actor,
                    "reason", reason, "stationId", station, "at", Instant.now().toString()));
        }

        Map<String, Object> snapshot() {
            var result = new LinkedHashMap<String, Object>();
            result.put("lotId", id);
            result.put("waferIds", wafers);
            result.put("route", route);
            result.put("status", held ? "HELD" : finished() ? "COMPLETED" : "ACTIVE");
            result.put("completedStations", index);
            result.put("nextStation", finished() ? null : route.get(index));
            result.put("holdReason", holdReason);
            result.put("history", List.copyOf(history));
            return result;
        }
    }
}
