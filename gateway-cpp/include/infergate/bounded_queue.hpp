#pragma once

#include <condition_variable>
#include <cstddef>
#include <deque>
#include <mutex>
#include <optional>
#include <utility>

namespace infergate {

template <typename T>
class BoundedQueue {
public:
    explicit BoundedQueue(std::size_t max_depth) : max_depth_(max_depth) {}

    BoundedQueue(const BoundedQueue&) = delete;
    BoundedQueue& operator=(const BoundedQueue&) = delete;

    // Non-blocking enqueue: returns false immediately if full or closed.
    bool try_push(T item) {
        std::lock_guard<std::mutex> lock(mu_);
        if (closed_ || queue_.size() >= max_depth_) {
            return false;
        }
        queue_.push_back(std::move(item));
        cv_not_empty_.notify_one();
        return true;
    }

    // Blocking pop: returns std::nullopt when closed and empty.
    std::optional<T> pop() {
        std::unique_lock<std::mutex> lock(mu_);
        cv_not_empty_.wait(lock, [this] { return closed_ || !queue_.empty(); });
        if (queue_.empty()) {
            return std::nullopt;
        }
        T item = std::move(queue_.front());
        queue_.pop_front();
        return item;
    }

    void close() {
        {
            std::lock_guard<std::mutex> lock(mu_);
            closed_ = true;
        }
        cv_not_empty_.notify_all();
    }

    std::size_t size() const {
        std::lock_guard<std::mutex> lock(mu_);
        return queue_.size();
    }

    std::size_t capacity() const noexcept { return max_depth_; }

    bool is_closed() const {
        std::lock_guard<std::mutex> lock(mu_);
        return closed_;
    }

private:
    const std::size_t max_depth_;
    mutable std::mutex mu_;
    std::condition_variable cv_not_empty_;
    std::deque<T> queue_;
    bool closed_{false};
};

}  // namespace infergate
