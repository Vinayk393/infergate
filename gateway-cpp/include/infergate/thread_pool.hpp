#pragma once

#include "infergate/bounded_queue.hpp"

#include <cstddef>
#include <functional>
#include <future>
#include <memory>
#include <optional>
#include <thread>
#include <type_traits>
#include <vector>

namespace infergate {

class ThreadPool {
public:
    ThreadPool(std::size_t num_workers, std::size_t max_queue_depth)
        : queue_(max_queue_depth) {
        workers_.reserve(num_workers);
        for (std::size_t i = 0; i < num_workers; ++i) {
            workers_.emplace_back([this] { worker_loop(); });
        }
    }

    ~ThreadPool() { shutdown(); }

    ThreadPool(const ThreadPool&) = delete;
    ThreadPool& operator=(const ThreadPool&) = delete;

    template <typename F>
    auto try_submit(F&& fn) -> std::optional<std::future<std::invoke_result_t<F>>> {
        using R = std::invoke_result_t<F>;
        auto task = std::make_shared<std::packaged_task<R()>>(std::forward<F>(fn));
        std::future<R> fut = task->get_future();
        if (!queue_.try_push([task]() { (*task)(); })) {
            return std::nullopt;
        }
        return fut;
    }

    std::size_t queue_depth() const { return queue_.size(); }
    std::size_t max_queue_depth() const noexcept { return queue_.capacity(); }
    std::size_t worker_count() const noexcept { return workers_.size(); }

    void shutdown() {
        queue_.close();
        for (auto& w : workers_) {
            if (w.joinable()) {
                w.join();
            }
        }
    }

private:
    void worker_loop() {
        while (auto task = queue_.pop()) {
            (*task)();
        }
    }

    BoundedQueue<std::function<void()>> queue_;
    std::vector<std::thread> workers_;
};

}  // namespace infergate
