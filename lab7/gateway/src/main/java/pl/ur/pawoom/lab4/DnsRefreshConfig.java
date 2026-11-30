package pl.ur.pawoom.lab4;

import io.netty.resolver.DefaultAddressResolverGroup;
import org.springframework.cloud.gateway.config.HttpClientCustomizer;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;

/**
 * LAB7: bramka po restarcie usługi trafiała pod jej stary adres IP.
 *
 * Usługi rejestrują się w Eurece nazwą DNS kontenera (np. payment-service). Po
 * `docker compose restart` kontener może dostać inny adres IP, a domyślny resolver Netty
 * pamięta odpowiedź DNS Dockera przez jej TTL (600 s) - przez 10 minut bramka łączyła się
 * z innym kontenerem (Connection refused, 500). Resolver JVM korzysta z pamięci
 * podręcznej o czasie ustawionym w GatewayApplication (networkaddress.cache.ttl = 5 s).
 */
@Configuration
public class DnsRefreshConfig {

    @Bean
    public HttpClientCustomizer jvmDnsResolver() {
        return httpClient -> httpClient.resolver(DefaultAddressResolverGroup.INSTANCE);
    }
}
