#pragma once

#include <array>
#include <cctype>
#include <cstdint>
#include <iomanip>
#include <random>
#include <sstream>
#include <string>
#include <string_view>

namespace infergate {

struct TraceContext {
    std::string trace_id;     // 32 lowercase hex chars
    std::string span_id;      // 16 lowercase hex chars
    std::string traceparent;  // 00-<trace_id>-<span_id>-01
};

inline bool is_lower_hex(std::string_view s) {
    if (s.empty()) return false;
    bool all_zero = true;
    for (char c : s) {
        if (!((c >= '0' && c <= '9') || (c >= 'a' && c <= 'f'))) {
            return false;
        }
        if (c != '0') all_zero = false;
    }
    return !all_zero;
}

inline std::string random_hex_bytes(std::size_t num_bytes) {
    thread_local std::mt19937_64 rng([] {
        std::random_device rd;
        std::seed_seq seq{rd(), rd(), rd(), rd()};
        return std::mt19937_64(seq);
    }());

    std::ostringstream oss;
    oss << std::hex << std::setfill('0');
    std::size_t generated = 0;
    while (generated < num_bytes) {
        uint64_t val = rng();
        for (int i = 0; i < 8 && generated < num_bytes; ++i, ++generated) {
            uint8_t byte = static_cast<uint8_t>((val >> (i * 8)) & 0xff);
            oss << std::setw(2) << static_cast<unsigned int>(byte);
        }
    }
    return oss.str();
}

// Parses incoming W3C traceparent ("00-<32hex>-<16hex>-<2hex>") or generates a new one.
// Always creates a fresh child span_id for downstream propagation.
inline TraceContext parse_or_generate_traceparent(std::string_view header) {
    std::string trace_id;
    // Expected length: 2 + 1 + 32 + 1 + 16 + 1 + 2 = 55
    if (header.size() == 55 && header[2] == '-' && header[35] == '-' && header[52] == '-' &&
        header.substr(0, 2) == "00") {
        auto tid = header.substr(3, 32);
        auto sid = header.substr(36, 16);
        auto flags = header.substr(53, 2);
        bool flags_hex = ((flags[0] >= '0' && flags[0] <= '9') || (flags[0] >= 'a' && flags[0] <= 'f')) &&
                         ((flags[1] >= '0' && flags[1] <= '9') || (flags[1] >= 'a' && flags[1] <= 'f'));
        if (is_lower_hex(tid) && is_lower_hex(sid) && flags_hex) {
            trace_id = std::string(tid);
        }
    }

    if (trace_id.empty()) {
        trace_id = random_hex_bytes(16);
    }
    std::string span_id = random_hex_bytes(8);
    std::string traceparent = "00-" + trace_id + "-" + span_id + "-01";
    return TraceContext{std::move(trace_id), std::move(span_id), std::move(traceparent)};
}

}  // namespace infergate
