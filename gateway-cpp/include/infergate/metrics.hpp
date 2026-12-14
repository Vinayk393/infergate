#pragma once

#include <array>
#include <atomic>
#include <cstddef>
#include <cstdint>
#include <iomanip>
#include <sstream>
#include <string>

namespace infergate {

class MetricsRegistry {
public:
    static constexpr std::array<double, 12> kDurationBucketsMs = {
        1.0, 5.0, 10.0, 15.0, 25.0, 50.0, 100.0, 250.0, 500.0, 1000.0, 2500.0, 5000.0};

    void inc_requests() noexcept { requests_total_.fetch_add(1, std::memory_order_relaxed); }
    void inc_rejected_429() noexcept { rejected_429_total_.fetch_add(1, std::memory_order_relaxed); }
    void inc_cache_hits() noexcept { cache_hits_total_.fetch_add(1, std::memory_order_relaxed); }

    void observe_duration_ms(double ms) noexcept {
        for (std::size_t i = 0; i < kDurationBucketsMs.size(); ++i) {
            if (ms <= kDurationBucketsMs[i]) {
                bucket_counts_[i].fetch_add(1, std::memory_order_relaxed);
            }
        }
        duration_count_.fetch_add(1, std::memory_order_relaxed);
        uint64_t us = static_cast<uint64_t>(ms * 1000.0);
        duration_sum_us_.fetch_add(us, std::memory_order_relaxed);
    }

    std::string render_prometheus(std::size_t queue_depth) const {
        std::ostringstream out;
        out << "# HELP infergate_requests_total Total /v1/infer requests received\n"
            << "# TYPE infergate_requests_total counter\n"
            << "infergate_requests_total " << requests_total_.load(std::memory_order_relaxed) << "\n\n"
            << "# HELP infergate_rejected_429_total Total requests rejected with HTTP 429\n"
            << "# TYPE infergate_rejected_429_total counter\n"
            << "infergate_rejected_429_total " << rejected_429_total_.load(std::memory_order_relaxed) << "\n\n"
            << "# HELP infergate_cache_hits_total Total LRU cache hits\n"
            << "# TYPE infergate_cache_hits_total counter\n"
            << "infergate_cache_hits_total " << cache_hits_total_.load(std::memory_order_relaxed) << "\n\n"
            << "# HELP infergate_queue_depth Current bounded worker queue depth\n"
            << "# TYPE infergate_queue_depth gauge\n"
            << "infergate_queue_depth " << queue_depth << "\n\n"
            << "# HELP infergate_request_duration_ms Request duration histogram in milliseconds\n"
            << "# TYPE infergate_request_duration_ms histogram\n";

        for (std::size_t i = 0; i < kDurationBucketsMs.size(); ++i) {
            out << "infergate_request_duration_ms_bucket{le=\"" << static_cast<uint64_t>(kDurationBucketsMs[i])
                << "\"} " << bucket_counts_[i].load(std::memory_order_relaxed) << "\n";
        }
        uint64_t total_count = duration_count_.load(std::memory_order_relaxed);
        double sum_ms = static_cast<double>(duration_sum_us_.load(std::memory_order_relaxed)) / 1000.0;
        out << "infergate_request_duration_ms_bucket{le=\"+Inf\"} " << total_count << "\n"
            << "infergate_request_duration_ms_sum " << std::fixed << std::setprecision(3) << sum_ms << "\n"
            << "infergate_request_duration_ms_count " << total_count << "\n";
        return out.str();
    }

private:
    std::atomic<uint64_t> requests_total_{0};
    std::atomic<uint64_t> rejected_429_total_{0};
    std::atomic<uint64_t> cache_hits_total_{0};
    std::array<std::atomic<uint64_t>, kDurationBucketsMs.size()> bucket_counts_{};
    std::atomic<uint64_t> duration_count_{0};
    std::atomic<uint64_t> duration_sum_us_{0};
};

}  // namespace infergate
