import com.sun.net.httpserver.HttpServer;
import java.io.IOException;
import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.util.concurrent.Executors;

/** Minimal MES entry point; business operations will be added separately. */
public class MesServer {
    public static void main(String[] args) throws IOException {
        var server = HttpServer.create(new InetSocketAddress(8081), 0);
        server.setExecutor(Executors.newVirtualThreadPerTaskExecutor());
        server.createContext("/", exchange -> {
            try (exchange) {
                int status;
                String body;
                if (!exchange.getRequestURI().getPath().equals("/health")) {
                    status = 404;
                    body = "{\"error\":\"not_found\"}";
                } else if (!exchange.getRequestMethod().equals("GET")) {
                    status = 405;
                    body = "{\"error\":\"method_not_allowed\"}";
                    exchange.getResponseHeaders().set("Allow", "GET");
                } else {
                    status = 200;
                    body = "{\"service\":\"mes\",\"status\":\"up\"}";
                }
                var bytes = body.getBytes(StandardCharsets.UTF_8);
                exchange.getResponseHeaders().set("Content-Type", "application/json; charset=utf-8");
                exchange.sendResponseHeaders(status, bytes.length);
                exchange.getResponseBody().write(bytes);
            }
        });
        Runtime.getRuntime().addShutdownHook(new Thread(() -> server.stop(1)));
        server.start();
        System.out.println("MES listening on port 8081");
    }
}
