package pipeline.testdb;

import org.flywaydb.core.Flyway;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.jdbc.datasource.DriverManagerDataSource;

import java.io.IOException;
import java.net.ServerSocket;
import java.nio.file.*;
import java.util.*;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.stream.Stream;

/**
 * A throwaway PostgreSQL server for tests: initdb into a temp folder, listening on 127.0.0.1 at a free port, stopped
 * when the JVM exits. It never touches another server. Each test class gets its own database with every Flyway
 * migration applied. Needs the PostgreSQL server binaries (PG_BIN, or /usr/lib/postgresql/N/bin); without them
 * available() is false and the tests skip.
 */
public final class TempPostgres {
    private static TempPostgres instance;
    private static final AtomicInteger DBS = new AtomicInteger();
    private final Path bin;
    private final Path dir;
    private final int port;

    private TempPostgres(Path bin) throws Exception {
        this.bin = bin;
        this.dir = Files.createTempDirectory("pgtest");
        this.port = freePort();
        run(List.of(bin.resolve("initdb").toString(), "-D", dir.resolve("data").toString(), "-U", "postgres",
                "--auth=trust", "--encoding=UTF8", "--no-instructions"), 120);
        run(List.of(bin.resolve("pg_ctl").toString(), "-D", dir.resolve("data").toString(), "-l", dir.resolve("log").toString(),
                "-w", "-t", "60", "-o", "-p " + port + " -c listen_addresses=127.0.0.1 -k " + dir + " -c fsync=off", "start"), 90);
        Runtime.getRuntime().addShutdownHook(new Thread(this::stop));
    }

    private static int freePort() throws IOException {
        try (ServerSocket s = new ServerSocket(0)) { return s.getLocalPort(); }
    }

    private static void run(List<String> cmd, int timeoutS) throws Exception {
        Process p = new ProcessBuilder(cmd).redirectErrorStream(true).start();
        String out = new String(p.getInputStream().readAllBytes());
        if (!p.waitFor(timeoutS, TimeUnit.SECONDS) || p.exitValue() != 0)
            throw new IllegalStateException(String.join(" ", cmd.subList(0, 1)) + " failed: " + out);
    }

    private void stop() {
        try { run(List.of(bin.resolve("pg_ctl").toString(), "-D", dir.resolve("data").toString(), "-m", "immediate", "stop"), 30); }
        catch (Exception ignored) { }
        try (Stream<Path> s = Files.walk(dir)) {
            s.sorted(Comparator.reverseOrder()).forEach(f -> { try { Files.deleteIfExists(f); } catch (IOException ignored) { } });
        } catch (Exception ignored) { }
    }

    static Path findBin() {
        String env = System.getenv("PG_BIN");
        if (env != null && Files.isExecutable(Path.of(env, "initdb"))) return Path.of(env);
        Path root = Path.of("/usr/lib/postgresql");
        if (!Files.isDirectory(root)) return null;
        try (Stream<Path> s = Files.list(root)) {
            return s.map(v -> v.resolve("bin")).filter(b -> Files.isExecutable(b.resolve("initdb")) && Files.isExecutable(b.resolve("pg_ctl")))
                    .max(Comparator.comparing(b -> {
                        try { return Integer.parseInt(b.getParent().getFileName().toString()); } catch (Exception e) { return 0; }
                    })).orElse(null);
        } catch (IOException e) {
            return null;
        }
    }

    /** True when a server can be started here (initdb refuses to run as root, so root skips too). */
    public static boolean available() {
        return findBin() != null && !"root".equals(System.getProperty("user.name"));
    }

    private static synchronized TempPostgres server() throws Exception {
        if (instance == null) instance = new TempPostgres(findBin());
        return instance;
    }

    /** A fresh database with every migration applied. */
    public static JdbcTemplate freshDatabase() throws Exception {
        TempPostgres pg = server();
        String name = "t" + ProcessHandle.current().pid() + "_" + DBS.incrementAndGet();
        new JdbcTemplate(pg.ds("postgres")).execute("create database " + name);
        DriverManagerDataSource ds = pg.ds(name);
        Flyway.configure().dataSource(ds).locations("classpath:db/migration").load().migrate();
        return new JdbcTemplate(ds);
    }

    private DriverManagerDataSource ds(String db) {
        DriverManagerDataSource ds = new DriverManagerDataSource("jdbc:postgresql://127.0.0.1:" + port + "/" + db, "postgres", "");
        ds.setDriverClassName("org.postgresql.Driver");
        return ds;
    }
}
