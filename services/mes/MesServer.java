import com.sun.net.httpserver.HttpExchange;
import com.sun.net.httpserver.HttpServer;
import java.io.IOException;
import java.net.InetSocketAddress;
import java.net.URLDecoder;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.sql.Connection;
import java.sql.DriverManager;
import java.sql.PreparedStatement;
import java.sql.SQLException;
import java.security.MessageDigest;
import java.time.Instant;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.Executors;

/** SQLite-backed MES demo with transactional state and audit history. */
public class MesServer {
    private static final int MAX_BODY = 65_536;
    private static Store STORE;
    private static final String SERVICE_TOKEN = System.getenv().getOrDefault("MES_SERVICE_TOKEN", "");

    public static void main(String[] args) throws Exception {
        if (SERVICE_TOKEN.length() < 32) throw new IllegalArgumentException("MES_SERVICE_TOKEN must contain at least 32 characters");
        STORE = new Store(Path.of(System.getenv().getOrDefault("MES_DB_PATH", "data/mes.sqlite")));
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
        Runtime.getRuntime().addShutdownHook(new Thread(() -> {
            server.stop(1);
            STORE.close();
        }));
        server.start();
        System.out.println("MES listening on port 8081 (SQLite persistence)");
    }

    private static void dispatch(HttpExchange exchange) throws IOException {
        String path = exchange.getRequestURI().getPath();
        if (path.equals("/health")) {
            method(exchange, "GET");
            respond(exchange, 200, Map.of("service", "mes", "status", "up"));
            return;
        }
        if (!MessageDigest.isEqual(
                ("Bearer " + SERVICE_TOKEN).getBytes(StandardCharsets.UTF_8),
                exchange.getRequestHeaders().getFirst("Authorization") == null ? new byte[0]
                        : exchange.getRequestHeaders().getFirst("Authorization").getBytes(StandardCharsets.UTF_8))) {
            throw new ApiError(401, "service_auth_required", "Internal service authentication required");
        }
        if (path.equals("/lots")) {
            method(exchange, "GET", "POST");
            if (exchange.getRequestMethod().equals("GET")) {
                var page = page(exchange, 50);
                respond(exchange, 200, STORE.list(page[0], page[1]));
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
            if (parts.length == 4 && parts[3].equals("history")) {
                method(exchange, "GET");
                var page = page(exchange, 100);
                respond(exchange, 200, STORE.history(lotId, page[0], page[1]));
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
            if (parts.length == 4 && parts[3].equals("split")) {
                method(exchange, "POST");
                var form = form(exchange, Set.of("childLotId", "waferIds", "reason", "actor"));
                var child = STORE.split(lotId, identifier(required(form, "childLotId")),
                        identifiers(required(form, "waferIds"), 100), required(form, "reason"), required(form, "actor"));
                exchange.getResponseHeaders().set("Location", "/lots/" + child.get("lotId"));
                respond(exchange, 201, child);
                return;
            }
            if (parts.length == 4 && parts[3].equals("rework")) {
                method(exchange, "POST");
                var form = form(exchange, Set.of("stationId", "reason", "actor"));
                respond(exchange, 200, STORE.rework(lotId, identifier(required(form, "stationId")),
                        required(form, "reason"), required(form, "actor")));
                return;
            }
        }
        throw new ApiError(404, "not_found", "Unknown endpoint");
    }

    private static int[] page(HttpExchange exchange, int defaultLimit) {
        int limit = defaultLimit;
        int offset = 0;
        var seen = new java.util.HashSet<String>();
        String query = exchange.getRequestURI().getRawQuery();
        if (query != null && !query.isEmpty()) {
            for (String pair : query.split("&", -1)) {
                String[] field = pair.split("=", -1);
                if (field.length != 2 || !Set.of("limit", "offset").contains(field[0])
                        || !seen.add(field[0]) || !field[1].matches("[0-9]{1,9}")) {
                    throw new ApiError(400, "invalid_request", "Use integer limit and offset");
                }
                int value = Integer.parseInt(field[1]);
                if (field[0].equals("limit")) limit = value;
                else offset = value;
            }
        }
        if (limit < 1 || limit > 100) throw new ApiError(400, "invalid_request", "limit must be 1-100");
        return new int[] {limit, offset};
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

    /** SQLite is the source of truth; no lots or histories are cached across requests. */
    private static class Store implements AutoCloseable {
        private final Connection db;

        Store(Path path) throws Exception {
            path = path.toAbsolutePath().normalize();
            Files.createDirectories(path.getParent());
            Class.forName("org.sqlite.JDBC");
            db = DriverManager.getConnection("jdbc:sqlite:" + path);
            try {
                execute("PRAGMA foreign_keys=ON");
                execute("PRAGMA busy_timeout=5000");
                execute("PRAGMA journal_mode=WAL");
                execute("PRAGMA synchronous=FULL");
                execute("PRAGMA cache_size=-8192");
                execute("PRAGMA temp_store=FILE");
                tx(true, () -> {
                    int version = count("PRAGMA user_version");
                    if (version < 0 || version > 2) throw new SQLException("Unsupported schema version");
                    if (version == 0) {
                        execute("CREATE TABLE lots (id TEXT PRIMARY KEY, station_index INTEGER NOT NULL DEFAULT 0, held INTEGER NOT NULL DEFAULT 0 CHECK(held IN (0,1)), hold_reason TEXT, event_count INTEGER NOT NULL DEFAULT 0)");
                        execute("CREATE TABLE wafers (id TEXT PRIMARY KEY, lot_id TEXT NOT NULL REFERENCES lots(id), position INTEGER NOT NULL, UNIQUE(lot_id, position))");
                        execute("CREATE TABLE route (lot_id TEXT NOT NULL REFERENCES lots(id), position INTEGER NOT NULL, station TEXT NOT NULL, PRIMARY KEY(lot_id, position), UNIQUE(lot_id, station))");
                        execute("CREATE TABLE events (lot_id TEXT NOT NULL REFERENCES lots(id), sequence INTEGER NOT NULL, type TEXT NOT NULL, actor TEXT NOT NULL, reason TEXT NOT NULL, station TEXT NOT NULL, at TEXT NOT NULL, PRIMARY KEY(lot_id, sequence))");
                        execute("PRAGMA user_version=1");
                    }
                    if (version < 2) {
                        // v2：拆批的母批與重工次數；既有批次 parent_id 為 NULL、rework_count 為 0。
                        execute("ALTER TABLE lots ADD COLUMN parent_id TEXT REFERENCES lots(id)");
                        execute("ALTER TABLE lots ADD COLUMN rework_count INTEGER NOT NULL DEFAULT 0");
                        execute("PRAGMA user_version=2");
                    }
                    return null;
                });
            } catch (Exception error) {
                db.close();
                throw error;
            }
        }

        synchronized Map<String, Object> create(String id, List<String> wafers, List<String> route, String actor) {
            String operator = text(actor, 128, "actor");
            return tx(true, () -> {
                if (count("SELECT count(*) FROM lots WHERE id=?", id) != 0)
                    throw new ApiError(409, "lot_exists", "Lot already exists");
                for (String wafer : wafers) {
                    if (count("SELECT count(*) FROM wafers WHERE id=?", wafer) != 0)
                        throw new ApiError(409, "wafer_exists", "Wafer already belongs to a lot: " + wafer);
                }
                execute("INSERT INTO lots(id) VALUES(?)", id);
                for (int i = 0; i < wafers.size(); i++)
                    execute("INSERT INTO wafers VALUES(?,?,?)", wafers.get(i), id, i);
                for (int i = 0; i < route.size(); i++)
                    execute("INSERT INTO route VALUES(?,?,?)", id, i, route.get(i));
                var lot = new Lot(id, wafers, route);
                lot.event("CREATE", operator, "", "");
                save(lot);
                return lot.snapshot();
            });
        }

        synchronized Map<String, Object> list(int limit, int offset) {
            return tx(false, () -> {
                var results = new ArrayList<Map<String, Object>>();
                var ids = strings("SELECT id FROM lots ORDER BY rowid LIMIT ? OFFSET ?", limit, offset);
                for (String id : ids) {
                    var summary = load(id, false).snapshot();
                    summary.remove("history");
                    summary.remove("historyTruncated");
                    results.add(summary);
                }
                return Map.of("lots", results, "limit", limit, "offset", offset,
                        "total", count("SELECT count(*) FROM lots"));
            });
        }

        synchronized Map<String, Object> get(String id) {
            return tx(false, () -> load(id, true).snapshot());
        }

        synchronized Map<String, Object> history(String id, int limit, int offset) {
            return tx(false, () -> {
                if (count("SELECT count(*) FROM lots WHERE id=?", id) == 0)
                    throw new ApiError(404, "lot_not_found", "Unknown lot");
                return Map.of("history", events(id, limit, offset, false), "limit", limit,
                        "offset", offset, "total", count("SELECT event_count FROM lots WHERE id=?", id));
            });
        }

        synchronized Map<String, Object> act(String id, String action, String actor, String detail) {
            String operator = text(actor, 128, "actor");
            return tx(true, () -> {
                Lot lot = load(id, true);
                if (action.equals("pass")) {
                    String station = identifier(detail);
                    if (lot.held) throw new ApiError(409, "lot_held", "Release the lot before passing a station");
                    if (lot.finished()) throw new ApiError(409, "lot_completed", "Lot has completed its route");
                    if (!lot.route.get(lot.index).equals(station))
                        throw new ApiError(409, "wrong_station", "Expected station: " + lot.route.get(lot.index));
                    lot.index++;
                    lot.event("PASS", operator, "", station);
                } else if (action.equals("hold")) {
                    if (lot.finished()) throw new ApiError(409, "lot_completed", "Completed lot cannot be held");
                    if (lot.held) throw new ApiError(409, "already_held", "Lot is already held");
                    lot.holdReason = text(detail, 512, "reason");
                    lot.held = true;
                    lot.event("HOLD", operator, lot.holdReason, "");
                } else {
                    if (!lot.held) throw new ApiError(409, "not_held", "Lot is not held");
                    String reason = text(detail, 512, "reason");
                    lot.held = false;
                    lot.holdReason = null;
                    lot.event("RELEASE", operator, reason, "");
                }
                save(lot);
                return lot.snapshot();
            });
        }

        /** 拆批：指定片號移到新子批；子批沿用路線、目前站點與 hold 狀態，母批至少留一片。 */
        synchronized Map<String, Object> split(String id, String childId, List<String> wafers, String reason, String actor) {
            String operator = text(actor, 128, "actor");
            String why = text(reason, 512, "reason");
            return tx(true, () -> {
                Lot parent = load(id, true);
                if (parent.finished()) throw new ApiError(409, "lot_completed", "Completed lot cannot be split");
                if (count("SELECT count(*) FROM lots WHERE id=?", childId) != 0)
                    throw new ApiError(409, "lot_exists", "Lot already exists");
                for (String wafer : wafers) {
                    if (!parent.wafers.contains(wafer))
                        throw new ApiError(409, "wafer_not_in_lot", "Wafer does not belong to the lot: " + wafer);
                }
                if (wafers.size() >= parent.wafers.size())
                    throw new ApiError(409, "split_all_wafers", "At least one wafer must stay in the parent lot");
                String station = parent.route.get(parent.index);
                var child = new Lot(childId, wafers, parent.route);
                child.index = parent.index;
                child.held = parent.held;
                child.holdReason = parent.holdReason;
                child.parent = id;
                child.reworkCount = parent.reworkCount;
                execute("INSERT INTO lots(id, parent_id) VALUES(?,?)", childId, id);
                for (int i = 0; i < wafers.size(); i++)
                    execute("UPDATE wafers SET lot_id=?, position=? WHERE id=?", childId, i, wafers.get(i));
                for (int i = 0; i < parent.route.size(); i++)
                    execute("INSERT INTO route VALUES(?,?,?)", childId, i, parent.route.get(i));
                child.event("SPLIT_FROM", operator, why + "（母批 " + id + "）", station);
                save(child);
                parent.wafers.removeAll(wafers);
                parent.event("SPLIT", operator, why + "（子批 " + childId + "：" + String.join(",", wafers) + "）", station);
                save(parent);
                return child.snapshot();
            });
        }

        /** 重工：HELD 批次退回目前站或已完成的站重做，次數加一並解除 hold。 */
        synchronized Map<String, Object> rework(String id, String station, String reason, String actor) {
            String operator = text(actor, 128, "actor");
            String why = text(reason, 512, "reason");
            return tx(true, () -> {
                Lot lot = load(id, true);
                if (!lot.held) throw new ApiError(409, "not_held", "Only a held lot can be sent to rework");
                int target = lot.route.indexOf(station);
                if (target < 0) throw new ApiError(409, "station_not_in_route", "Station is not in the lot route");
                if (target > lot.index)
                    throw new ApiError(409, "station_not_reached", "Rework must return to the current or a completed station");
                lot.index = target;
                lot.held = false;
                lot.holdReason = null;
                lot.reworkCount++;
                lot.event("REWORK", operator, why, station);
                save(lot);
                return lot.snapshot();
            });
        }

        private Lot load(String id, boolean withHistory) throws SQLException {
            try (var statement = prepare("SELECT station_index,held,hold_reason,event_count,parent_id,rework_count FROM lots WHERE id=?", id);
                 var row = statement.executeQuery()) {
                if (!row.next()) throw new ApiError(404, "lot_not_found", "Unknown lot");
                var lot = new Lot(id, strings("SELECT id FROM wafers WHERE lot_id=? ORDER BY position", id),
                        strings("SELECT station FROM route WHERE lot_id=? ORDER BY position", id));
                lot.index = row.getInt(1);
                lot.held = row.getBoolean(2);
                lot.holdReason = row.getString(3);
                lot.eventCount = row.getInt(4);
                lot.parent = row.getString(5);
                lot.reworkCount = row.getInt(6);
                if (withHistory) lot.history.addAll(events(id, 100, 0, true));
                return lot;
            }
        }

        private List<Map<String, Object>> events(String id, int limit, int offset, boolean latest) throws SQLException {
            var result = new ArrayList<Map<String, Object>>();
            String order = latest ? "DESC" : "ASC";
            try (var statement = prepare("SELECT sequence,type,actor,reason,station,at FROM events WHERE lot_id=? ORDER BY sequence " + order + " LIMIT ? OFFSET ?", id, limit, offset);
                 var rows = statement.executeQuery()) {
                while (rows.next()) result.add(Map.of("sequence", rows.getInt(1), "type", rows.getString(2),
                        "actor", rows.getString(3), "reason", rows.getString(4), "stationId", rows.getString(5), "at", rows.getString(6)));
            }
            if (latest) java.util.Collections.reverse(result);
            return result;
        }

        private void save(Lot lot) throws SQLException {
            execute("UPDATE lots SET station_index=?, held=?, hold_reason=?, event_count=?, rework_count=? WHERE id=?",
                    lot.index, lot.held ? 1 : 0, lot.holdReason, lot.eventCount, lot.reworkCount, lot.id);
            var event = lot.history.getLast();
            execute("INSERT INTO events VALUES(?,?,?,?,?,?,?)", lot.id, event.get("sequence"), event.get("type"),
                    event.get("actor"), event.get("reason"), event.get("stationId"), event.get("at"));
        }

        private PreparedStatement prepare(String sql, Object... args) throws SQLException {
            var statement = db.prepareStatement(sql);
            try {
                for (int i = 0; i < args.length; i++) statement.setObject(i + 1, args[i]);
                return statement;
            } catch (SQLException error) {
                statement.close();
                throw error;
            }
        }

        private void execute(String sql, Object... args) throws SQLException {
            try (var statement = prepare(sql, args)) { statement.execute(); }
        }

        private int count(String sql, Object... args) throws SQLException {
            try (var statement = prepare(sql, args); var rows = statement.executeQuery()) {
                return rows.next() ? rows.getInt(1) : 0;
            }
        }

        private List<String> strings(String sql, Object... args) throws SQLException {
            var result = new ArrayList<String>();
            try (var statement = prepare(sql, args); var rows = statement.executeQuery()) {
                while (rows.next()) result.add(rows.getString(1));
            }
            return result;
        }

        private interface Work<T> { T run() throws SQLException; }

        private <T> T tx(boolean write, Work<T> work) {
            boolean begun = false;
            try {
                execute(write ? "BEGIN IMMEDIATE" : "BEGIN");
                begun = true;
                T result = work.run();
                execute("COMMIT");
                return result;
            } catch (SQLException | RuntimeException error) {
                if (begun) {
                    try { execute("ROLLBACK"); }
                    catch (SQLException rollback) { error.addSuppressed(rollback); }
                }
                if (error instanceof ApiError api) throw api;
                if (error instanceof SQLException sql) {
                    System.err.println("SQLite operation failed; code=" + sql.getErrorCode());
                    if ((sql.getErrorCode() & 255) == 5 || (sql.getErrorCode() & 255) == 6)
                        throw new ApiError(503, "storage_busy", "Database is busy; check state before retrying");
                    throw new ApiError(500, "storage_error", "Database operation failed");
                }
                throw (RuntimeException) error;
            }
        }

        @Override public synchronized void close() {
            try { db.close(); }
            catch (SQLException error) { System.err.println("SQLite close failed"); }
        }
    }

    private static class Lot {
        final String id;
        final List<String> wafers;
        final List<String> route;
        String parent;
        int reworkCount;
        final List<Map<String, Object>> history = new ArrayList<>();
        int index;
        int eventCount;
        boolean held;
        String holdReason;

        Lot(String id, List<String> wafers, List<String> route) {
            this.id = id;
            this.wafers = new ArrayList<>(wafers);
            this.route = route;
        }

        boolean finished() { return index == route.size(); }

        void event(String type, String actor, String reason, String station) {
            history.add(Map.of("sequence", ++eventCount, "type", type, "actor", actor,
                    "reason", reason, "stationId", station, "at", Instant.now().toString()));
            if (history.size() > 100) history.removeFirst();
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
            result.put("parentLotId", parent);
            result.put("reworkCount", reworkCount);
            result.put("history", List.copyOf(history));
            result.put("historyTotal", eventCount);
            result.put("historyTruncated", eventCount > history.size());
            return result;
        }
    }
}
