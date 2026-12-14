#include "infergate/bounded_queue.hpp"
#include "infergate/gateway.hpp"
#include "infergate/lru_cache.hpp"
#include "infergate/rate_limiter.hpp"
#include "infergate/sha256.hpp"
#include "infergate/thread_pool.hpp"
#include "infergate/trace_context.hpp"

#include <gtest/gtest.h>
#include <httplib.h>
#include <nlohmann/json.hpp>

#include <atomic>
#include <chrono>
#include <future>
#include <string>
#include <thread>
#include <vector>

using namespace std::chrono_literals;

TEST(BoundedQueueTest, FifoOrderingAndRejectionWhenFull) {
    infergate::BoundedQueue<int> q(3);
    EXPECT_TRUE(q.try_push(1));
    EXPECT_TRUE(q.try_push(2));
    EXPECT_TRUE(q.try_push(3));
    EXPECT_FALSE(q.try_push(4));  // Saturated
    EXPECT_EQ(q.size(), 3u);

    EXPECT_EQ(q.pop(), 1);
    EXPECT_EQ(q.pop(), 2);
    EXPECT_TRUE(q.try_push(4));
    EXPECT_EQ(q.pop(), 3);
    EXPECT_EQ(q.pop(), 4);

    q.close();
    EXPECT_EQ(q.pop(), std::nullopt);
    EXPECT_FALSE(q.try_push(5));
}

TEST(ThreadPoolTest, GracefulShutdownAndQueueSaturation) {
    infergate::ThreadPool pool(1, 2);
    std::promise<void> gate;
    std::shared_future<void> gate_fut = gate.get_future().share();

    auto f1 = pool.try_submit([gate_fut] {
        gate_fut.wait();
        return 1;
    });
    ASSERT_TRUE(f1.has_value());

    // Wait briefly so worker picks up f1 and blocks on gate_fut
    std::this_thread::sleep_for(20ms);

    // Queue capacity is 2: next two should enqueue, third should reject
    auto f2 = pool.try_submit([] { return 2; });
    auto f3 = pool.try_submit([] { return 3; });
    auto f4 = pool.try_submit([] { return 4; });

    EXPECT_TRUE(f2.has_value());
    EXPECT_TRUE(f3.has_value());
    EXPECT_FALSE(f4.has_value());

    gate.set_value();
    EXPECT_EQ(f1->get(), 1);
    EXPECT_EQ(f2->get(), 2);
    EXPECT_EQ(f3->get(), 3);
    pool.shutdown();
}

TEST(RateLimiterTest, BurstAndRefillEnforcement) {
    infergate::TokenBucketRateLimiter limiter(10.0, 3.0);  // 10 req/s, burst 3
    auto t0 = infergate::TokenBucketRateLimiter::Clock::now();

    EXPECT_TRUE(limiter.allow_at("k1", t0));
    EXPECT_TRUE(limiter.allow_at("k1", t0));
    EXPECT_TRUE(limiter.allow_at("k1", t0));
    EXPECT_FALSE(limiter.allow_at("k1", t0));

    // Different key has independent bucket
    EXPECT_TRUE(limiter.allow_at("k2", t0));

    // Advance 150ms -> refills 1.5 tokens -> 1 request allowed, next rejected
    auto t1 = t0 + 150ms;
    EXPECT_TRUE(limiter.allow_at("k1", t1));
    EXPECT_FALSE(limiter.allow_at("k1", t1));
}

TEST(LruCacheTest, EvictionTtlAndConcurrency) {
    infergate::LruCache<std::string> cache(2, 100ms);
    auto t0 = infergate::LruCache<std::string>::Clock::now();

    cache.put_at("a", "1", t0);
    cache.put_at("b", "2", t0);
    EXPECT_EQ(cache.get_at("a", t0), "1");  // 'a' is now MRU, 'b' is LRU

    cache.put_at("c", "3", t0);            // evicts 'b'
    EXPECT_EQ(cache.get_at("b", t0), std::nullopt);
    EXPECT_EQ(cache.get_at("a", t0), "1");
    EXPECT_EQ(cache.get_at("c", t0), "3");

    // TTL expiry
    EXPECT_EQ(cache.get_at("a", t0 + 150ms), std::nullopt);

    // Concurrent stress under TSan
    infergate::LruCache<int> concurrent_cache(32, 5000ms);
    std::vector<std::thread> threads;
    for (int t = 0; t < 8; ++t) {
        threads.emplace_back([&concurrent_cache, t] {
            for (int i = 0; i < 100; ++i) {
                std::string k = "key_" + std::to_string((t * 7 + i) % 48);
                concurrent_cache.put(k, i);
                (void)concurrent_cache.get(k);
            }
        });
    }
    for (auto& th : threads) th.join();
    EXPECT_LE(concurrent_cache.size(), 32u);
}

TEST(TraceContextTest, ParseAndGenerateW3C) {
    auto gen = infergate::parse_or_generate_traceparent("");
    EXPECT_EQ(gen.trace_id.size(), 32u);
    EXPECT_EQ(gen.span_id.size(), 16u);
    EXPECT_EQ(gen.traceparent, "00-" + gen.trace_id + "-" + gen.span_id + "-01");

    const std::string incoming = "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01";
    auto prop = infergate::parse_or_generate_traceparent(incoming);
    EXPECT_EQ(prop.trace_id, "4bf92f3577b34da6a3ce929d0e0e4736");
    EXPECT_NE(prop.span_id, "00f067aa0ba902b7");
    EXPECT_EQ(prop.span_id.size(), 16u);

    // Invalid all-zero trace_id falls back to generated
    auto invalid = infergate::parse_or_generate_traceparent("00-00000000000000000000000000000000-00f067aa0ba902b7-01");
    EXPECT_NE(invalid.trace_id, "00000000000000000000000000000000");
}

TEST(Sha256Test, KnownVector) {
    EXPECT_EQ(infergate::sha256_hex("abc"),
              "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad");
}

TEST(GatewayHttpTest, ValidationAuthCacheAndQueueSaturation429) {
    // Start embedded mock upstream
    httplib::Server mock_upstream;
    std::atomic<bool> block_upstream{false};
    std::mutex block_mu;
    std::condition_variable block_cv;

    mock_upstream.Get("/readyz", [](const httplib::Request&, httplib::Response& res) {
        res.status = 200;
        res.set_content(R"({"status":"ready"})", "application/json");
    });

    mock_upstream.Post("/v1/generate", [&](const httplib::Request& req, httplib::Response& res) {
        if (block_upstream.load()) {
            std::unique_lock<std::mutex> lk(block_mu);
            block_cv.wait(lk, [&] { return !block_upstream.load(); });
        }
        auto j = nlohmann::json::parse(req.body);
        nlohmann::json out = {
            {"model", j.value("model", "mock")},
            {"output", "ok:" + j.at("prompt").get<std::string>()},
            {"traceparent_seen", req.get_header_value("traceparent")}
        };
        res.status = 200;
        res.set_content(out.dump(), "application/json");
    });

    int up_port = mock_upstream.bind_to_any_port("127.0.0.1");
    ASSERT_GT(up_port, 0);
    std::thread up_thread([&] { mock_upstream.listen_after_bind(); });
    mock_upstream.wait_until_ready();

    infergate::GatewayConfig cfg;
    cfg.host = "127.0.0.1";
    cfg.port = 0;
    cfg.upstream_url = "http://127.0.0.1:" + std::to_string(up_port);
    cfg.api_key = "secret-test-key";
    cfg.worker_threads = 1;
    cfg.max_queue_depth = 1;
    cfg.http_server_threads = 16;
    cfg.max_payload_bytes = 256;

    infergate::Gateway gw(cfg);
    int gw_port = gw.start_async();
    ASSERT_GT(gw_port, 0);

    httplib::Client cli("127.0.0.1", gw_port);
    httplib::Headers auth = {{"X-API-Key", "secret-test-key"}};

    // 1. Healthz/Readyz unauthenticated
    auto hz = cli.Get("/healthz");
    ASSERT_TRUE(hz);
    EXPECT_EQ(hz->status, 200);

    auto rz = cli.Get("/readyz");
    ASSERT_TRUE(rz);
    EXPECT_EQ(rz->status, 200);

    // 2. Unauthorized without API key
    auto unauth = cli.Post("/v1/infer", R"({"prompt":"hi"})", "application/json");
    ASSERT_TRUE(unauth);
    EXPECT_EQ(unauth->status, 401);

    // 3. Malformed JSON -> 400
    auto bad_json = cli.Post("/v1/infer", auth, "{bad", "application/json");
    ASSERT_TRUE(bad_json);
    EXPECT_EQ(bad_json->status, 400);

    // 4. Missing prompt -> 400
    auto missing_prompt = cli.Post("/v1/infer", auth, R"({"model":"x"})", "application/json");
    ASSERT_TRUE(missing_prompt);
    EXPECT_EQ(missing_prompt->status, 400);

    // 5. Oversized payload -> 413
    std::string big(300, 'a');
    auto too_big = cli.Post("/v1/infer", auth, std::string(R"({"prompt":")") + big + R"("})", "application/json");
    ASSERT_TRUE(too_big);
    EXPECT_EQ(too_big->status, 413);

    // 6. Valid request -> 200 + trace propagation + cache hit on second call
    httplib::Headers traced_auth = {
        {"X-API-Key", "secret-test-key"},
        {"traceparent", "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01"}};
    auto ok1 = cli.Post("/v1/infer", traced_auth, R"({"prompt":"hello"})", "application/json");
    ASSERT_TRUE(ok1);
    EXPECT_EQ(ok1->status, 200);
    auto j1 = nlohmann::json::parse(ok1->body);
    EXPECT_FALSE(j1.at("cached").get<bool>());
    EXPECT_EQ(j1.at("trace_id").get<std::string>(), "4bf92f3577b34da6a3ce929d0e0e4736");
    EXPECT_EQ(ok1->get_header_value("X-Trace-Id"), "4bf92f3577b34da6a3ce929d0e0e4736");

    auto ok2 = cli.Post("/v1/infer", traced_auth, R"({"prompt":"hello"})", "application/json");
    ASSERT_TRUE(ok2);
    EXPECT_EQ(ok2->status, 200);
    auto j2 = nlohmann::json::parse(ok2->body);
    EXPECT_TRUE(j2.at("cached").get<bool>());

    // 7. Queue saturation -> 429 with Retry-After: 1
    block_upstream.store(true);
    std::vector<std::future<int>> futures;
    for (int i = 0; i < 6; ++i) {
        futures.push_back(std::async(std::launch::async, [&, i] {
            httplib::Client c("127.0.0.1", gw_port);
            auto r = c.Post("/v1/infer", auth,
                            R"({"prompt":"sat_)" + std::to_string(i) + R"(","bypass_cache":true})",
                            "application/json");
            return r ? r->status : 0;
        }));
    }
    std::this_thread::sleep_for(80ms);
    {
        std::lock_guard<std::mutex> lk(block_mu);
        block_upstream.store(false);
    }
    block_cv.notify_all();

    int count_429 = 0;
    int count_200 = 0;
    for (auto& f : futures) {
        int s = f.get();
        if (s == 429) ++count_429;
        if (s == 200) ++count_200;
    }
    EXPECT_GE(count_429, 1);
    EXPECT_GE(count_200, 1);

    // 8. Metrics endpoint
    auto met = cli.Get("/metrics", auth);
    ASSERT_TRUE(met);
    EXPECT_EQ(met->status, 200);
    EXPECT_NE(met->body.find("infergate_requests_total"), std::string::npos);
    EXPECT_NE(met->body.find("infergate_rejected_429_total"), std::string::npos);
    EXPECT_NE(met->body.find("infergate_cache_hits_total"), std::string::npos);
    EXPECT_NE(met->body.find("infergate_request_duration_ms_bucket"), std::string::npos);

    gw.stop();
    mock_upstream.stop();
    up_thread.join();
}
