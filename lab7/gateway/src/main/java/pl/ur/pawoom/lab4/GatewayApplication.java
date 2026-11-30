package pl.ur.pawoom.lab4;

import java.util.Map;
import org.springframework.boot.SpringApplication;
import org.springframework.boot.autoconfigure.SpringBootApplication;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.RestController;

@SpringBootApplication
@RestController
public class GatewayApplication {
    public static void main(String[] args) {
        // LAB7: krótka pamięć DNS - po restarcie kontenera usługi nowy adres IP jest widoczny po 5 s
        // (patrz DnsRefreshConfig). Ustawiane przed pierwszym rozwiązaniem nazwy.
        java.security.Security.setProperty("networkaddress.cache.ttl", "5");
        java.security.Security.setProperty("networkaddress.cache.negative.ttl", "1");
        SpringApplication.run(GatewayApplication.class, args);
    }

    @GetMapping("/health")
    public Map<String, String> health() {
        return Map.of("status", "ok", "service", "API-GATEWAY");
    }
}
