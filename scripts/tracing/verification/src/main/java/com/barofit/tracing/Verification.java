package com.barofit.tracing;

import com.sun.net.httpserver.HttpServer;
import com.zaxxer.hikari.HikariConfig;
import com.zaxxer.hikari.HikariDataSource;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import java.net.InetSocketAddress;
import java.sql.Connection;
import java.nio.charset.StandardCharsets;
import java.util.concurrent.*;

/** Isolated diagnostics fixture. Never connect this to the production database. */
public final class Verification {
  private static final Logger log = LoggerFactory.getLogger(Verification.class);
  public static void main(String[] args) throws Exception {
    String db = System.getenv("DB_URL");
    if (db == null || !db.contains("tracing-verification-db"))
      throw new IllegalArgumentException("Only the isolated verification DB is allowed");
    HikariConfig config = new HikariConfig();
    config.setJdbcUrl(db);
    config.setUsername(System.getenv("DB_USERNAME"));
    config.setPassword(System.getenv("DB_PASSWORD"));
    config.setMaximumPoolSize(1);
    config.setMinimumIdle(1);
    config.setConnectionTimeout(500);
    config.setPoolName("isolated-one-connection");
    HikariDataSource pool = new HikariDataSource(config);
    ExecutorService workers = Executors.newFixedThreadPool(2);
    HttpServer server = HttpServer.create(new InetSocketAddress(8080), 16);
    server.createContext("/", exchange -> {
      int status = 200;
      String result = "ok";
      try {
        switch (exchange.getRequestURI().getPath()) {
          case "/upstream-503" -> { status = 503; result = "isolated upstream unavailable"; }
          case "/pool-timeout" -> {
            try (Connection held = pool.getConnection()) {
              Future<?> waiter = workers.submit(() -> {
                try (Connection ignored = pool.getConnection()) { return null; }
                catch (Exception e) { throw new CompletionException(e); }
              });
              waiter.get(2, TimeUnit.SECONDS);
            }
          }
          case "/slow-query" -> {
            try (Connection c = pool.getConnection(); var s = c.createStatement()) {
              s.execute("SELECT pg_sleep(0.8)");
            }
          }
          default -> {
            try (Connection c = pool.getConnection(); var s = c.createStatement()) {
              s.execute("SELECT 1");
            }
          }
        }
      } catch (Exception error) {
        status = 503;
        result = "isolated connection pool timeout";
        log.warn("verification=pool-timeout max_connections=1 timeout_ms=500 exception_type={}", error.getClass().getSimpleName());
      }
      log.info("verification={} status={}", exchange.getRequestURI().getPath(), status);
      byte[] bytes = result.getBytes(StandardCharsets.UTF_8);
      exchange.sendResponseHeaders(status, bytes.length);
      exchange.getResponseBody().write(bytes);
      exchange.close();
    });
    server.setExecutor(Executors.newFixedThreadPool(4));
    server.start();
  }
}
