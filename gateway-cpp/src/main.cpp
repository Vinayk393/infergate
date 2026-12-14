#include "infergate/gateway.hpp"

#include <csignal>
#include <cstdlib>
#include <iostream>
#include <string>

namespace {

std::string env_str(const char* name, const std::string& def) {
    const char* v = std::getenv(name);
    return (v && *v) ? std::string(v) : def;
}

std::size_t env_size(const char* name, std::size_t def) {
    const char* v = std::getenv(name);
    if (!v || !*v) return def;
    try {
        return static_cast<std::size_t>(std::stoull(v));
    } catch (...) {
        return def;
    }
}

double env_double(const char* name, double def) {
    const char* v = std::getenv(name);
    if (!v || !*v) return def;
    try {
        return std::stod(v);
    } catch (...) {
        return def;
    }
}

infergate::Gateway* g_gateway = nullptr;

void signal_handler(int) {
    if (g_gateway) {
        g_gateway->stop();
    }
}

}  // namespace

int main() {
    infergate::GatewayConfig cfg;
    cfg.host = env_str("GATEWAY_HOST", "0.0.0.0");
    cfg.port = static_cast<int>(env_size("GATEWAY_PORT", 8080));
    cfg.upstream_url = env_str("UPSTREAM_URL", "http://upstream-mock:8001");
    cfg.jobs_api_url = env_str("JOBS_API_URL", "http://jobs-api:8082");
    cfg.api_key = env_str("INFERGATE_API_KEY", "");
    cfg.worker_threads = env_size("WORKER_THREADS", 16);
    cfg.max_queue_depth = env_size("MAX_QUEUE_DEPTH", 64);
    cfg.http_server_threads = env_size("HTTP_SERVER_THREADS", 512);
    cfg.rate_limit_rps = env_double("RATE_LIMIT_RPS", 10000.0);
    cfg.rate_limit_burst = env_double("RATE_LIMIT_BURST", 10000.0);
    cfg.cache_capacity = env_size("CACHE_CAPACITY", 1024);
    cfg.cache_ttl_ms = env_size("CACHE_TTL_MS", 60000);
    cfg.upstream_timeout_ms = env_size("UPSTREAM_TIMEOUT_MS", 2000);
    cfg.max_payload_bytes = env_size("MAX_PAYLOAD_BYTES", 65536);
    cfg.otel_endpoint = env_str("OTEL_EXPORTER_OTLP_ENDPOINT", "");

    infergate::Gateway gw(cfg);
    g_gateway = &gw;

    std::signal(SIGINT, signal_handler);
    std::signal(SIGTERM, signal_handler);

    std::cout << "gateway-cpp listening on " << cfg.host << ":" << cfg.port
              << " upstream=" << cfg.upstream_url
              << " workers=" << cfg.worker_threads
              << " max_queue=" << cfg.max_queue_depth << std::endl;

    if (!gw.listen()) {
        std::cerr << "Failed to bind/listen on " << cfg.host << ":" << cfg.port << std::endl;
        return 1;
    }
    return 0;
}
