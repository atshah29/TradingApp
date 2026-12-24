#include "market_data.h"

#include <atomic>
#include <future>
#include <iostream>

namespace {
void check(bool condition, const char* message) {
    if (!condition) throw std::runtime_error(message);
}

void cacheAndTwitter() {
    std::atomic<int> calls{0};
    MarketData market({}, false, [&](const std::string& symbol, bool twitter) {
        ++calls;
        if (symbol == "FAIL") throw std::runtime_error("Provider failed.");
        return twitter ? "Twitter + news" : "News";
    });
    check(market.sentiment("TEST", false) == "News", "Cold lookup failed");
    std::vector<std::thread> readers;
    std::atomic<bool> incorrect{false};
    for (int i = 0; i < 4; ++i) readers.emplace_back([&] {
        for (int j = 0; j < 1000; ++j) {
            if (market.sentiment("TEST", false) != "Cached: News") incorrect = true;
        }
    });
    for (auto& reader : readers) reader.join();
    check(!incorrect && calls == 1, "Warm reads called the provider or returned an incorrect value");
    check(market.sentiment("TEST", true) == "Twitter + news", "Twitter did not bypass the cache");
    check(market.sentiment("TEST", true) == "Twitter + news" && calls == 3, "Twitter response was cached");
    check(market.sentiment("TEST", false) == "Cached: News", "Twitter overwrote cached news");
    for (int i = 0; i < 2; ++i) {
        bool threw = false;
        try { market.sentiment("FAIL", false); } catch (const std::runtime_error&) { threw = true; }
        check(threw, "Provider failure was hidden");
    }
    check(calls == 5, "A failed lookup was cached");
}

void slowMissDoesNotBlockHit() {
    std::promise<void> entered, release;
    auto gate = release.get_future().share();
    MarketData market({}, false, [&](const std::string& symbol, bool) {
        if (symbol == "SLOW") { entered.set_value(); gate.wait(); }
        return symbol;
    });
    market.sentiment("WARM", false);
    auto slow = std::async(std::launch::async, [&] { return market.sentiment("SLOW", false); });
    entered.get_future().wait();
    auto hit = std::async(std::launch::async, [&] { return market.sentiment("WARM", false); });
    const bool ready = hit.wait_for(std::chrono::seconds(2)) == std::future_status::ready;
    release.set_value();
    check(ready && hit.get() == "Cached: WARM", "Provider call held the cache mutex");
    check(slow.get() == "SLOW", "Slow lookup failed");
}
}

int main() {
    try {
        cacheAndTwitter();
        slowMissDoesNotBlockHit();
        std::cout << "Market data tests passed.\n";
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
