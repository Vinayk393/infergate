#pragma once

#include "infergate/lru_cache.hpp"
#include "infergate/metrics.hpp"
#include "infergate/otel_exporter.hpp"
#include "infergate/rate_limiter.hpp"
#include "infergate/thread_pool.hpp"

#include <httplib.h>
#include <nlohmann/json.hpp>

#include <cstddef>
#include <memory>
#include <string>

namespace infergate {

struct GatewayConfig {
    std::string host = "0.0.0.0";
    int port = 8080;
    std::string upstream_url = "http://localhost:8001";
    std::string jobs_api_url = "http://jobs-api:8082";
    std::string api_key;
    std::size_t worker_threads = 16;
    std::size_t max_queue_depth = 64;
    std::size_t http_server_threads = 512;
    double rate_limit_rps = 1000.0;
    double rate_limit_burst = 1000.0;
    std::size_t cache_capacity = 1024;
    std::size_t cache_ttl_ms = 60000;
    std::size_t upstream_timeout_ms = 2000;
    std::size_t max_payload_bytes = 65536;
    std::string otel_endpoint;
};

struct ParsedUrl {
    std::string host = "localhost";
    int port = 8001;
    std::string base_path;
};

ParsedUrl parse_http_url(const std::string& url);

class Gateway {
public:
    explicit Gateway(GatewayConfig config);
    ~Gateway();

    Gateway(const Gateway&) = delete;
    Gateway& operator=(const Gateway&) = delete;

    // Registers routes and starts listening (blocking).
    bool listen();

    // Starts listening on an ephemeral or configured port in a background thread (useful for tests).
    int start_async();
    void stop();

    MetricsRegistry& metrics() noexcept { return metrics_; }

private:
    void setup_routes();
    bool is_authorized(const httplib::Request& req) const;
    std::string client_key(const httplib::Request& req) const;

    void handle_healthz(const httplib::Request& req, httplib::Response& res);
    void handle_readyz(const httplib::Request& req, httplib::Response& res);
    void handle_metrics(const httplib::Request& req, httplib::Response& res);
    void handle_infer(const httplib::Request& req, httplib::Response& res);
    void handle_jobs_proxy(const httplib::Request& req, httplib::Response& res);

    GatewayConfig config_;
    ParsedUrl upstream_;
    ParsedUrl jobs_api_;
    ThreadPool pool_;
    TokenBucketRateLimiter rate_limiter_;
    LruCache<nlohmann::json> cache_;
    MetricsRegistry metrics_;
    OtelExporter otel_;
    std::unique_ptr<httplib::Server> server_;
    std::thread server_thread_;
};

}  // namespace infergate
