#include "infergate/gateway.hpp"
#include "infergate/sha256.hpp"
#include "infergate/trace_context.hpp"

#include <chrono>
#include <iomanip>
#include <sstream>
#include <stdexcept>

namespace infergate {

ParsedUrl parse_http_url(const std::string& url) {
    ParsedUrl out;
    std::string rest = url;
    if (rest.rfind("http://", 0) == 0) {
        rest = rest.substr(7);
    } else if (rest.rfind("https://", 0) == 0) {
        rest = rest.substr(8);
    }

    auto slash_pos = rest.find('/');
    std::string host_port = (slash_pos == std::string::npos) ? rest : rest.substr(0, slash_pos);
    if (slash_pos != std::string::npos) {
        out.base_path = rest.substr(slash_pos);
        if (out.base_path == "/") {
            out.base_path.clear();
        }
    }

    auto colon_pos = host_port.rfind(':');
    if (colon_pos != std::string::npos) {
        out.host = host_port.substr(0, colon_pos);
        try {
            out.port = std::stoi(host_port.substr(colon_pos + 1));
        } catch (...) {
            out.port = 80;
        }
    } else {
        out.host = host_port;
        out.port = 80;
    }
    return out;
}

namespace {

std::string make_cache_key(const std::string& model, const std::string& prompt,
                           int max_tokens, double temperature) {
    std::ostringstream oss;
    oss << model << "\n" << max_tokens << "\n" << std::fixed << std::setprecision(4)
        << temperature << "\n" << prompt;
    return sha256_hex(oss.str());
}

void write_json(httplib::Response& res, int status, const nlohmann::json& body) {
    res.status = status;
    res.set_content(body.dump(), "application/json");
}

}  // namespace

Gateway::Gateway(GatewayConfig config)
    : config_(std::move(config)),
      upstream_(parse_http_url(config_.upstream_url)),
      jobs_api_(parse_http_url(config_.jobs_api_url)),
      pool_(config_.worker_threads, config_.max_queue_depth),
      rate_limiter_(config_.rate_limit_rps, config_.rate_limit_burst),
      cache_(config_.cache_capacity, std::chrono::milliseconds(config_.cache_ttl_ms)),
      otel_(config_.otel_endpoint, "gateway-cpp"),
      server_(std::make_unique<httplib::Server>()) {
    const std::size_t http_threads = config_.http_server_threads;
    server_->new_task_queue = [http_threads] {
        return new httplib::ThreadPool(http_threads);
    };
    server_->set_keep_alive_max_count(10000);
    server_->set_keep_alive_timeout(60);
    server_->set_payload_max_length(config_.max_payload_bytes + 4096);
    setup_routes();
}

Gateway::~Gateway() {
    stop();
}

void Gateway::setup_routes() {
    server_->Get("/healthz", [this](const httplib::Request& req, httplib::Response& res) {
        handle_healthz(req, res);
    });
    server_->Get("/readyz", [this](const httplib::Request& req, httplib::Response& res) {
        handle_readyz(req, res);
    });
    server_->Get("/metrics", [this](const httplib::Request& req, httplib::Response& res) {
        handle_metrics(req, res);
    });
    server_->Post("/v1/infer", [this](const httplib::Request& req, httplib::Response& res) {
        handle_infer(req, res);
    });
    server_->Post("/v1/jobs", [this](const httplib::Request& req, httplib::Response& res) {
        handle_jobs_proxy(req, res);
    });
    server_->Get("/v1/jobs", [this](const httplib::Request& req, httplib::Response& res) {
        handle_jobs_proxy(req, res);
    });
    server_->Get(R"(/v1/jobs/([^/]+))", [this](const httplib::Request& req, httplib::Response& res) {
        handle_jobs_proxy(req, res);
    });
}

bool Gateway::listen() {
    return server_->listen(config_.host, config_.port);
}

int Gateway::start_async() {
    int bound_port = config_.port;
    if (bound_port == 0) {
        bound_port = server_->bind_to_any_port(config_.host);
        if (bound_port <= 0) {
            return -1;
        }
        server_thread_ = std::thread([this] { server_->listen_after_bind(); });
    } else {
        if (!server_->bind_to_port(config_.host, bound_port)) {
            return -1;
        }
        server_thread_ = std::thread([this] { server_->listen_after_bind(); });
    }
    server_->wait_until_ready();
    return bound_port;
}

void Gateway::stop() {
    if (server_ && server_->is_running()) {
        server_->stop();
    }
    if (server_thread_.joinable()) {
        server_thread_.join();
    }
    pool_.shutdown();
}

bool Gateway::is_authorized(const httplib::Request& req) const {
    if (config_.api_key.empty()) {
        return true;
    }
    if (req.has_header("X-API-Key")) {
        return req.get_header_value("X-API-Key") == config_.api_key;
    }
    if (req.has_header("Authorization")) {
        std::string auth = req.get_header_value("Authorization");
        const std::string prefix = "Bearer ";
        if (auth.rfind(prefix, 0) == 0) {
            return auth.substr(prefix.size()) == config_.api_key;
        }
    }
    return false;
}

std::string Gateway::client_key(const httplib::Request& req) const {
    if (req.has_header("X-API-Key")) {
        auto k = req.get_header_value("X-API-Key");
        if (!k.empty()) return "key:" + k;
    }
    return "ip:" + (req.remote_addr.empty() ? std::string("unknown") : req.remote_addr);
}

void Gateway::handle_healthz(const httplib::Request&, httplib::Response& res) {
    write_json(res, 200, {{"status", "ok"}, {"service", "gateway-cpp"}});
}

void Gateway::handle_readyz(const httplib::Request&, httplib::Response& res) {
    httplib::Client cli(upstream_.host, upstream_.port);
    cli.set_connection_timeout(std::chrono::milliseconds(500));
    cli.set_read_timeout(std::chrono::milliseconds(500));
    auto r = cli.Get((upstream_.base_path + "/readyz").c_str());
    if (r && r->status == 200) {
        write_json(res, 200, {{"status", "ready"}, {"upstream", "ok"}});
    } else {
        write_json(res, 503, {{"status", "not_ready"}, {"upstream", "unreachable"}});
    }
}

void Gateway::handle_metrics(const httplib::Request& req, httplib::Response& res) {
    if (!is_authorized(req)) {
        write_json(res, 401, {{"error", "unauthorized"}, {"message", "Invalid or missing API key"}});
        return;
    }
    res.status = 200;
    res.set_content(metrics_.render_prometheus(pool_.queue_depth()),
                    "text/plain; version=0.0.4; charset=utf-8");
}

void Gateway::handle_infer(const httplib::Request& req, httplib::Response& res) {
    const auto req_start = std::chrono::steady_clock::now();
    metrics_.inc_requests();

    auto finish_metrics = [&]() {
        const auto elapsed = std::chrono::steady_clock::now() - req_start;
        double ms = std::chrono::duration<double, std::milli>(elapsed).count();
        metrics_.observe_duration_ms(ms);
        return ms;
    };

    if (!is_authorized(req)) {
        finish_metrics();
        write_json(res, 401, {{"error", "unauthorized"}, {"message", "Invalid or missing X-API-Key"}});
        return;
    }

    if (req.body.size() > config_.max_payload_bytes) {
        finish_metrics();
        write_json(res, 413, {{"error", "payload_too_large"}, {"message", "Request body exceeds max payload size"}});
        return;
    }

    nlohmann::json body;
    try {
        body = nlohmann::json::parse(req.body);
    } catch (const std::exception&) {
        finish_metrics();
        write_json(res, 400, {{"error", "invalid_json"}, {"message", "Malformed JSON body"}});
        return;
    }

    if (!body.is_object() || !body.contains("prompt") || !body["prompt"].is_string() ||
        body["prompt"].get<std::string>().empty()) {
        finish_metrics();
        write_json(res, 400, {{"error", "validation_error"}, {"message", "'prompt' must be a non-empty string"}});
        return;
    }

    std::string prompt = body["prompt"].get<std::string>();
    std::string model = body.value("model", std::string("mock-llm-7b"));
    int max_tokens = body.value("max_tokens", 128);
    double temperature = body.value("temperature", 0.0);
    bool bypass_cache = body.value("bypass_cache", false);

    if (max_tokens <= 0 || max_tokens > 8192) {
        finish_metrics();
        write_json(res, 400, {{"error", "validation_error"}, {"message", "'max_tokens' must be between 1 and 8192"}});
        return;
    }

    std::string incoming_tp = req.has_header("traceparent") ? req.get_header_value("traceparent") : "";
    TraceContext trace = parse_or_generate_traceparent(incoming_tp);
    res.set_header("X-Trace-Id", trace.trace_id);
    res.set_header("traceparent", trace.traceparent);

    if (!rate_limiter_.allow(client_key(req))) {
        metrics_.inc_rejected_429();
        finish_metrics();
        res.set_header("Retry-After", "1");
        write_json(res, 429, {{"error", "rate_limited"}, {"message", "Rate limit exceeded"}});
        return;
    }

    const std::string cache_key = make_cache_key(model, prompt, max_tokens, temperature);
    if (!bypass_cache) {
        if (auto cached = cache_.get(cache_key)) {
            metrics_.inc_cache_hits();
            double total_ms = finish_metrics();
            nlohmann::json out = *cached;
            out["cached"] = true;
            out["trace_id"] = trace.trace_id;
            out["gateway_latency_ms"] = total_ms;
            write_json(res, 200, out);
            return;
        }
    }

    nlohmann::json upstream_payload = {
        {"prompt", prompt},
        {"model", model},
        {"max_tokens", max_tokens},
        {"temperature", temperature},
    };
    const std::string payload_str = upstream_payload.dump();
    const std::string upstream_host = upstream_.host;
    const int upstream_port = upstream_.port;
    const std::string upstream_path = upstream_.base_path + "/v1/generate";
    const std::size_t timeout_ms = config_.upstream_timeout_ms;
    const std::string traceparent = trace.traceparent;

    struct UpstreamResult {
        int status = 502;
        nlohmann::json body;
    };

    auto fut_opt = pool_.try_submit([upstream_host, upstream_port, upstream_path, payload_str,
                                     timeout_ms, traceparent]() -> UpstreamResult {
        thread_local std::unique_ptr<httplib::Client> tls_cli;
        thread_local std::string tls_target;
        std::string target = upstream_host + ":" + std::to_string(upstream_port);
        if (!tls_cli || tls_target != target) {
            tls_cli = std::make_unique<httplib::Client>(upstream_host, upstream_port);
            tls_cli->set_keep_alive(true);
            tls_target = target;
        }
        tls_cli->set_connection_timeout(std::chrono::milliseconds(timeout_ms));
        tls_cli->set_read_timeout(std::chrono::milliseconds(timeout_ms));
        tls_cli->set_write_timeout(std::chrono::milliseconds(timeout_ms));

        httplib::Headers headers = {{"traceparent", traceparent}};
        auto r = tls_cli->Post(upstream_path.c_str(), headers, payload_str, "application/json");
        if (!r) {
            auto err = r.error();
            if (err == httplib::Error::Read || err == httplib::Error::ConnectionTimeout ||
                err == httplib::Error::Write) {
                return UpstreamResult{
                    504,
                    {{"error", "upstream_timeout"}, {"message", "Upstream request timed out"}}};
            }
            return UpstreamResult{
                502,
                {{"error", "upstream_unreachable"}, {"message", "Failed to connect to upstream"}}};
        }

        if (r->status >= 500) {
            int status = (r->status == 504) ? 504 : 502;
            return UpstreamResult{
                status,
                {{"error", "upstream_error"},
                 {"message", "Upstream returned HTTP " + std::to_string(r->status)}}};
        }

        try {
            auto parsed = nlohmann::json::parse(r->body);
            return UpstreamResult{200, std::move(parsed)};
        } catch (const std::exception&) {
            return UpstreamResult{
                502,
                {{"error", "upstream_invalid_json"}, {"message", "Upstream returned invalid JSON"}}};
        }
    });

    if (!fut_opt.has_value()) {
        metrics_.inc_rejected_429();
        finish_metrics();
        res.set_header("Retry-After", "1");
        write_json(res, 429, {{"error", "queue_full"}, {"message", "Worker queue saturated, retry later"}});
        return;
    }

    UpstreamResult result = fut_opt->get();
    double total_ms = finish_metrics();
    if (otel_.enabled()) {
        uint64_t end_ns = OtelExporter::now_ns();
        uint64_t dur_ns = static_cast<uint64_t>(total_ms * 1e6);
        otel_.emit(OtelSpan{
            trace.trace_id, trace.span_id, "", "POST /v1/infer",
            end_ns > dur_ns ? end_ns - dur_ns : end_ns, end_ns, result.status});
    }

    if (result.status != 200) {
        result.body["trace_id"] = trace.trace_id;
        write_json(res, result.status, result.body);
        return;
    }

    if (!bypass_cache) {
        cache_.put(cache_key, result.body);
    }

    result.body["cached"] = false;
    result.body["trace_id"] = trace.trace_id;
    result.body["gateway_latency_ms"] = total_ms;
    write_json(res, 200, result.body);
}

void Gateway::handle_jobs_proxy(const httplib::Request& req, httplib::Response& res) {
    if (!is_authorized(req)) {
        write_json(res, 401, {{"error", "unauthorized"}, {"message", "Invalid or missing X-API-Key"}});
        return;
    }

    std::string incoming_tp = req.has_header("traceparent") ? req.get_header_value("traceparent") : "";
    TraceContext trace = parse_or_generate_traceparent(incoming_tp);
    res.set_header("X-Trace-Id", trace.trace_id);
    res.set_header("traceparent", trace.traceparent);

    httplib::Client cli(jobs_api_.host, jobs_api_.port);
    cli.set_connection_timeout(std::chrono::milliseconds(config_.upstream_timeout_ms));
    cli.set_read_timeout(std::chrono::milliseconds(config_.upstream_timeout_ms));

    httplib::Headers headers = {{"traceparent", trace.traceparent}};
    if (req.has_header("Idempotency-Key")) {
        headers.emplace("Idempotency-Key", req.get_header_value("Idempotency-Key"));
    }
    if (req.has_header("X-API-Key")) {
        headers.emplace("X-API-Key", req.get_header_value("X-API-Key"));
    }
    if (req.has_header("X-Tenant-Id")) {
        headers.emplace("X-Tenant-Id", req.get_header_value("X-Tenant-Id"));
    }

    std::string target = jobs_api_.base_path + req.target;
    uint64_t t_start = OtelExporter::now_ns();
    httplib::Result r = (req.method == "POST")
                            ? cli.Post(target.c_str(), headers, req.body, "application/json")
                            : cli.Get(target.c_str(), headers);
    uint64_t t_end = OtelExporter::now_ns();
    if (otel_.enabled()) {
        otel_.emit(OtelSpan{trace.trace_id, trace.span_id, "", req.method + " " + req.path,
                            t_start, t_end, r ? r->status : 502});
    }
    if (!r) {
        write_json(res, 502, {{"error", "jobs_api_unreachable"}, {"message", "Jobs API unavailable"}, {"trace_id", trace.trace_id}});
        return;
    }
    res.status = r->status;
    res.set_content(r->body, "application/json");
}

}  // namespace infergate
