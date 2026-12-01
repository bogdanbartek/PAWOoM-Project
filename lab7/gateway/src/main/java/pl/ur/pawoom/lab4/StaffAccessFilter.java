package pl.ur.pawoom.lab4;

import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.util.List;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.cloud.gateway.filter.GatewayFilterChain;
import org.springframework.cloud.gateway.filter.GlobalFilter;
import org.springframework.core.Ordered;
import org.springframework.core.io.buffer.DataBuffer;
import org.springframework.http.HttpMethod;
import org.springframework.http.HttpStatus;
import org.springframework.http.MediaType;
import org.springframework.http.server.reactive.ServerHttpResponse;
import org.springframework.stereotype.Component;
import org.springframework.util.AntPathMatcher;
import org.springframework.web.server.ServerWebExchange;
import reactor.core.publisher.Mono;

/**
 * LAB7: role w bramce - klient a obsługa.
 *
 * Bramka jest jedynym wejściem z zewnątrz (usługi mają w compose tylko "expose").
 * Endpointy obsługi (przeglądy, serwis, dodawanie hulajnóg, katalog polis) i endpointy
 * wewnętrzne (rezerwacja, wynik przeglądu, dopisanie kaucji do płatności) wymagają
 * nagłówka X-Staff-Key. Bez niego bramka odpowiada 403 i nie przekazuje żądania dalej.
 * Usługi wołają się nawzajem przez Eurekę bezpośrednio, z pominięciem bramki, więc ten
 * filtr ich nie blokuje.
 */
@Component
public class StaffAccessFilter implements GlobalFilter, Ordered {

    static final String HEADER = "X-Staff-Key";

    private record Rule(HttpMethod method, String pattern) { }

    private static final List<Rule> STAFF_ONLY = List.of(
        // Flota: nowe hulajnogi, ręczne wydanie oraz wywołania wewnętrzne (Payment, Maintenance).
        new Rule(HttpMethod.POST, "/api/scooters"),
        new Rule(HttpMethod.PUT, "/api/scooters/*"),
        new Rule(HttpMethod.DELETE, "/api/scooters/*"),
        new Rule(HttpMethod.POST, "/api/scooters/*/rent"),
        new Rule(HttpMethod.POST, "/api/scooters/*/reserve"),
        new Rule(HttpMethod.POST, "/api/scooters/*/release"),
        new Rule(HttpMethod.POST, "/api/scooters/*/inspection-result"),
        new Rule(HttpMethod.POST, "/api/scooters/*/service-complete"),
        // Płatności: dopisanie i usunięcie kaucji robi INSURANCE-SERVICE.
        new Rule(HttpMethod.POST, "/api/payments/*/insurance"),
        new Rule(HttpMethod.DELETE, "/api/payments/*/insurance/*"),
        // Ubezpieczenia: lista zawiera dane osobowe wszystkich klientów.
        new Rule(HttpMethod.GET, "/api/insurances"),
        // Serwis: wszystkie zmiany zleceń (start, wynik przeglądu, koszt naprawy).
        new Rule(HttpMethod.POST, "/api/jobs"),
        new Rule(HttpMethod.POST, "/api/jobs/**"),
        // Katalog polis zmienia tylko ubezpieczyciel.
        new Rule(HttpMethod.POST, "/api/policies"),
        new Rule(HttpMethod.POST, "/api/policies/**"),
        // Ręczna konsumpcja zdarzeń (diagnostyka).
        new Rule(HttpMethod.POST, "/api/**/consume")
    );

    private final AntPathMatcher matcher = new AntPathMatcher();
    private final byte[] staffKey;

    public StaffAccessFilter(@Value("${pawoom.staff-key:}") String staffKey) {
        if (staffKey == null || staffKey.isBlank()) {
            throw new IllegalStateException("pawoom.staff-key (STAFF_API_KEY) must be set");
        }
        this.staffKey = staffKey.getBytes(StandardCharsets.UTF_8);
    }

    static boolean requiresStaff(HttpMethod method, String path, AntPathMatcher matcher) {
        return STAFF_ONLY.stream().anyMatch(r -> r.method().equals(method) && matcher.match(r.pattern(), path));
    }

    @Override
    public Mono<Void> filter(ServerWebExchange exchange, GatewayFilterChain chain) {
        var request = exchange.getRequest();
        if (!requiresStaff(request.getMethod(), request.getPath().value(), matcher)) {
            return chain.filter(exchange);
        }
        String given = request.getHeaders().getFirst(HEADER);
        // Porównanie w stałym czasie: czas odpowiedzi nie zdradza, ile znaków klucza się zgadza.
        if (given != null && MessageDigest.isEqual(staffKey, given.getBytes(StandardCharsets.UTF_8))) {
            return chain.filter(exchange);
        }
        return forbidden(exchange.getResponse());
    }

    private static Mono<Void> forbidden(ServerHttpResponse response) {
        response.setStatusCode(HttpStatus.FORBIDDEN);
        response.getHeaders().setContentType(MediaType.APPLICATION_JSON);
        response.getHeaders().set("X-Gateway", "lab4");  // jak default-filters dla przekazanych żądań
        byte[] body = "{\"detail\":\"Staff key required (X-Staff-Key)\"}".getBytes(StandardCharsets.UTF_8);
        DataBuffer buffer = response.bufferFactory().wrap(body);
        return response.writeWith(Mono.just(buffer));
    }

    @Override
    public int getOrder() {
        return Ordered.HIGHEST_PRECEDENCE;
    }
}
