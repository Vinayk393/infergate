#pragma once

#include <httplib.h>
#include <nlohmann/json.hpp>

#include <chrono>
#include <condition_variable>
#include <cstdint>
#include <deque>
#include <mutex>
#include <string>
#include <thread>

namespace infergate {

struct OtelSpan {
    std::string trace_id;
    std::string span_id;
    std::string parent_span_id;
    std::string name;
    uint64_t start_ns;
    uint64_t end_ns;
    int http_status;
};

class OtelExporter {
public:
    OtelExporter(std::string endpoint, std::string service_name)
        : endpoint_(std::move(endpoint)), service_name_(std::move(service_name)) {
        if (!endpoint_.empty()) {
            parse_endpoint();
            worker_ = std::thread([this] { run(); });
        }
    }

    ~OtelExporter() { stop(); }

    OtelExporter(const OtelExporter&) = delete;
    OtelExporter& operator=(const OtelExporter&) = delete;

    bool enabled() const noexcept { return !endpoint_.empty(); }

    void emit(OtelSpan span) {
        if (endpoint_.empty()) return;
        std::lock_guard<std::mutex> lock(mu_);
        if (stopped_ || queue_.size() >= 1024) return;
        queue_.push_back(std::move(span));
        cv_.notify_one();
    }

    void stop() {
        {
            std::lock_guard<std::mutex> lock(mu_);
            if (stopped_) return;
            stopped_ = true;
        }
        cv_.notify_all();
        if (worker_.joinable()) {
            worker_.join();
        }
    }

    static uint64_t now_ns() {
        return static_cast<uint64_t>(
            std::chrono::duration_cast<std::chrono::nanoseconds>(
                std::chrono::system_clock::now().time_since_epoch())
                .count());
    }

private:
    void parse_endpoint() {
        std::string rest = endpoint_;
        if (rest.rfind("http://", 0) == 0) rest = rest.substr(7);
        auto slash = rest.find('/');
        std::string hp = (slash == std::string::npos) ? rest : rest.substr(0, slash);
        auto colon = hp.rfind(':');
        if (colon != std::string::npos) {
            host_ = hp.substr(0, colon);
            port_ = std::stoi(hp.substr(colon + 1));
        } else {
            host_ = hp;
            port_ = 4318;
        }
    }

    void run() {
        httplib::Client cli(host_, port_);
        cli.set_connection_timeout(std::chrono::milliseconds(500));
        cli.set_read_timeout(std::chrono::milliseconds(500));

        while (true) {
            std::unique_lock<std::mutex> lock(mu_);
            cv_.wait(lock, [this] { return stopped_ || !queue_.empty(); });
            if (stopped_ && queue_.empty()) break;
            OtelSpan s = std::move(queue_.front());
            queue_.pop_front();
            lock.unlock();

            nlohmann::json span_obj = {
                {"traceId", s.trace_id},
                {"spanId", s.span_id},
                {"name", s.name},
                {"kind", 2},
                {"startTimeUnixNano", std::to_string(s.start_ns)},
                {"endTimeUnixNano", std::to_string(s.end_ns)},
                {"attributes", {{{"key", "http.status_code"}, {"value", {{"intValue", s.http_status}}}}}},
            };
            if (!s.parent_span_id.empty()) {
                span_obj["parentSpanId"] = s.parent_span_id;
            }

            nlohmann::json payload = {
                {"resourceSpans",
                 {{{"resource",
                    {{"attributes", {{{"key", "service.name"}, {"value", {{"stringValue", service_name_}}}}}}}},
                   {"scopeSpans", {{{"scope", {{"name", "infergate"}}}, {"spans", {span_obj}}}}}}}}};
            cli.Post("/v1/traces", payload.dump(), "application/json");
        }
    }

    std::string endpoint_;
    std::string service_name_;
    std::string host_ = "otel-collector";
    int port_ = 4318;
    std::mutex mu_;
    std::condition_variable cv_;
    std::deque<OtelSpan> queue_;
    bool stopped_{false};
    std::thread worker_;
};

}  // namespace infergate
