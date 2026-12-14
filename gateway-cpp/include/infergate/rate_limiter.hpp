#pragma once

#include <algorithm>
#include <chrono>
#include <mutex>
#include <string>
#include <unordered_map>

namespace infergate {

class TokenBucketRateLimiter {
public:
    using Clock = std::chrono::steady_clock;

    TokenBucketRateLimiter(double rate_per_sec, double burst_capacity)
        : rate_per_sec_(rate_per_sec), burst_capacity_(burst_capacity) {}

    bool allow(const std::string& key) {
        return allow_at(key, Clock::now());
    }

    bool allow_at(const std::string& key, Clock::time_point now) {
        if (rate_per_sec_ <= 0.0 || burst_capacity_ <= 0.0) {
            return true;  // Rate limiting disabled
        }

        std::lock_guard<std::mutex> lock(mu_);
        auto it = buckets_.find(key);
        if (it == buckets_.end()) {
            Bucket b{burst_capacity_ - 1.0, now};
            if (b.tokens < 0.0) {
                return false;
            }
            buckets_.emplace(key, b);
            return true;
        }

        auto& b = it->second;
        double elapsed = std::chrono::duration<double>(now - b.last_refill).count();
        if (elapsed > 0.0) {
            b.tokens = std::min(burst_capacity_, b.tokens + elapsed * rate_per_sec_);
            b.last_refill = now;
        }

        if (b.tokens >= 1.0) {
            b.tokens -= 1.0;
            return true;
        }
        return false;
    }

private:
    struct Bucket {
        double tokens;
        Clock::time_point last_refill;
    };

    const double rate_per_sec_;
    const double burst_capacity_;
    std::mutex mu_;
    std::unordered_map<std::string, Bucket> buckets_;
};

}  // namespace infergate
