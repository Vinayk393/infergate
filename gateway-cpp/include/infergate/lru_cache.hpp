#pragma once

#include <chrono>
#include <cstddef>
#include <list>
#include <mutex>
#include <optional>
#include <string>
#include <unordered_map>
#include <utility>

namespace infergate {

template <typename Value>
class LruCache {
public:
    using Clock = std::chrono::steady_clock;

    LruCache(std::size_t capacity, std::chrono::milliseconds ttl)
        : capacity_(capacity), ttl_(ttl) {}

    std::optional<Value> get(const std::string& key) {
        return get_at(key, Clock::now());
    }

    std::optional<Value> get_at(const std::string& key, Clock::time_point now) {
        if (capacity_ == 0) {
            return std::nullopt;
        }

        std::lock_guard<std::mutex> lock(mu_);
        auto it = map_.find(key);
        if (it == map_.end()) {
            return std::nullopt;
        }

        if (ttl_.count() > 0 && (now - it->second->expires_at) >= std::chrono::milliseconds(0)) {
            items_.erase(it->second);
            map_.erase(it);
            return std::nullopt;
        }

        items_.splice(items_.begin(), items_, it->second);
        return it->second->value;
    }

    void put(const std::string& key, Value value) {
        put_at(key, std::move(value), Clock::now());
    }

    void put_at(const std::string& key, Value value, Clock::time_point now) {
        if (capacity_ == 0) {
            return;
        }

        std::lock_guard<std::mutex> lock(mu_);
        auto exp = now + ttl_;
        auto it = map_.find(key);
        if (it != map_.end()) {
            it->second->value = std::move(value);
            it->second->expires_at = exp;
            items_.splice(items_.begin(), items_, it->second);
            return;
        }

        if (items_.size() >= capacity_) {
            auto& tail = items_.back();
            map_.erase(tail.key);
            items_.pop_back();
        }

        items_.push_front(Entry{key, std::move(value), exp});
        map_[key] = items_.begin();
    }

    std::size_t size() const {
        std::lock_guard<std::mutex> lock(mu_);
        return items_.size();
    }

private:
    struct Entry {
        std::string key;
        Value value;
        Clock::time_point expires_at;
    };

    const std::size_t capacity_;
    const std::chrono::milliseconds ttl_;
    mutable std::mutex mu_;
    std::list<Entry> items_;
    std::unordered_map<std::string, typename std::list<Entry>::iterator> map_;
};

}  // namespace infergate
