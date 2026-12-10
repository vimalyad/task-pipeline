package pipeline.api;

import jakarta.servlet.FilterChain;
import jakarta.servlet.ServletException;
import jakarta.servlet.http.Cookie;
import jakarta.servlet.http.HttpServletRequest;
import jakarta.servlet.http.HttpServletResponse;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Component;
import org.springframework.web.filter.OncePerRequestFilter;

import javax.crypto.Mac;
import javax.crypto.spec.SecretKeySpec;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.util.HexFormat;

/** Username + password login with an HMAC-signed session cookie. Everything under /api except login needs it. */
@Component
public class AuthFilter extends OncePerRequestFilter {
    public static final String COOKIE = "pl_session";
    private final byte[] secret;
    private final String user;
    private final String password;

    public AuthFilter(@Value("${pipeline.session-secret}") String secret,
                      @Value("${pipeline.dashboard-user}") String user,
                      @Value("${pipeline.dashboard-password}") String password) {
        this.secret = secret.getBytes(StandardCharsets.UTF_8);
        this.user = user;
        this.password = password;
    }

    /** Both checks always run, in constant time, so a wrong username and a wrong password look the same. */
    public boolean checkCredentials(String givenUser, String givenPassword) {
        boolean u = constantEquals(givenUser, user);
        boolean p = constantEquals(givenPassword, password);
        return givenUser != null && givenPassword != null && u & p;
    }

    private static boolean constantEquals(String given, String expected) {
        byte[] g = (given == null ? "" : given).getBytes(StandardCharsets.UTF_8);
        return MessageDigest.isEqual(g, expected.getBytes(StandardCharsets.UTF_8));
    }

    /** Signed session payload is "<expiry>|<user>"; sessions from before usernames existed no longer verify. */
    public String issue() {
        long exp = System.currentTimeMillis() + 30L * 24 * 3600 * 1000;
        return exp + "." + sign(payload(exp));
    }

    private String payload(long exp) {
        return exp + "|" + user;
    }

    private String sign(String s) {
        try {
            Mac m = Mac.getInstance("HmacSHA256");
            m.init(new SecretKeySpec(secret, "HmacSHA256"));
            return HexFormat.of().formatHex(m.doFinal(s.getBytes(StandardCharsets.UTF_8)));
        } catch (Exception e) {
            throw new IllegalStateException(e);
        }
    }

    private boolean valid(String token) {
        if (token == null || !token.contains(".")) return false;
        String[] parts = token.split("\\.", 2);
        try {
            if (Long.parseLong(parts[0]) < System.currentTimeMillis()) return false;
        } catch (NumberFormatException e) {
            return false;
        }
        return MessageDigest.isEqual(sign(payload(Long.parseLong(parts[0]))).getBytes(StandardCharsets.UTF_8), parts[1].getBytes(StandardCharsets.UTF_8));
    }

    @Override
    protected void doFilterInternal(HttpServletRequest req, HttpServletResponse res, FilterChain chain) throws ServletException, IOException {
        String path = req.getRequestURI();
        if (!path.startsWith("/api/") || path.equals("/api/login")) {
            chain.doFilter(req, res);
            return;
        }
        String token = null;
        if (req.getCookies() != null) for (Cookie c : req.getCookies()) if (COOKIE.equals(c.getName())) token = c.getValue();
        if (!valid(token)) {
            res.sendError(401);
            return;
        }
        chain.doFilter(req, res);
    }
}
