#include "market_data.h"

#include <algorithm>
#include <array>
#include <atomic>
#include <cmath>
#include <cstdio>
#include <exception>
#include <iomanip>
#include <iostream>
#include <numeric>

namespace {
using Clock = std::chrono::steady_clock;

std::string quote(const std::string& value) {
    std::string result = "'";
    for (char c : value) result += c == '\'' ? "'\\''" : std::string(1, c);
    return result + "'";
}

std::string fetch(const std::string& python, const std::string& mode, const std::string& symbol) {
    const auto command = quote(python) + " benchmarks/news_cache_benchmark.py --fetch --mode " +
                         quote(mode) + " --symbol " + quote(symbol);
    std::unique_ptr<FILE, decltype(&pclose)> pipe(popen(command.c_str(), "r"), pclose);
    if (!pipe) throw std::runtime_error("Could not launch sentiment provider.");
    std::array<char, 256> buffer;
    std::string result;
    while (fgets(buffer.data(), buffer.size(), pipe.get())) result += buffer.data();
    const int status = pclose(pipe.release());
    const std::string prefix = "The sentiment for " + symbol + " is: ";
    if (status != 0 || (result != prefix + "Positive\n" && result != prefix + "Negative\n" &&
                        result != prefix + "Neutral\n")) {
        throw std::runtime_error("Sentiment provider failed or returned an invalid result.");
    }
    return result;
}

struct Measurement {
    std::vector<double> milliseconds;
    double elapsedMilliseconds;
};

template<class F>
Measurement measure(int concurrency, int requests, F lookup) {
    Measurement result{std::vector<double>(requests), 0};
    std::mutex mutex;
    std::condition_variable gate;
    int ready = 0;
    bool started = false;
    std::exception_ptr failure;
    std::vector<std::thread> threads;
    for (int worker = 0; worker < concurrency; ++worker) {
        threads.emplace_back([&, worker] {
            {
                std::unique_lock<std::mutex> lock(mutex);
                ++ready;
                gate.notify_all();
                gate.wait(lock, [&] { return started; });
            }
            try {
                for (int index = worker; index < requests; index += concurrency) {
                    const auto begin = Clock::now();
                    const auto value = lookup();
                    const auto end = Clock::now();
                    if (value.empty()) throw std::runtime_error("Empty sentiment result.");
                    result.milliseconds[index] = std::chrono::duration<double, std::milli>(end - begin).count();
                }
            } catch (...) {
                std::lock_guard<std::mutex> lock(mutex);
                if (!failure) failure = std::current_exception();
            }
        });
    }
    std::unique_lock<std::mutex> lock(mutex);
    gate.wait(lock, [&] { return ready == concurrency; });
    const auto begin = Clock::now();
    started = true;
    lock.unlock();
    gate.notify_all();
    for (auto& thread : threads) thread.join();
    result.elapsedMilliseconds = std::chrono::duration<double, std::milli>(Clock::now() - begin).count();
    if (failure) std::rethrow_exception(failure);
    return result;
}

void report(const std::string& mode, int round, const std::string& path, int concurrency,
            int providerCalls, Measurement result) {
    auto& values = result.milliseconds;
    std::sort(values.begin(), values.end());
    const auto size = values.size();
    const double median = size % 2 ? values[size / 2] : (values[size / 2 - 1] + values[size / 2]) / 2;
    const double p95 = values[static_cast<std::size_t>(std::ceil(size * 0.95)) - 1];
    std::cout << mode << ',' << round << ',' << path << ',' << concurrency << ',' << size << ','
              << providerCalls << ',' << std::fixed << std::setprecision(9)
              << std::accumulate(values.begin(), values.end(), 0.0) / size << ',' << median << ','
              << p95 << ',' << result.elapsedMilliseconds << '\n' << std::flush;
}
}

int main(int argc, char** argv) {
    try {
        if (argc != 7) throw std::invalid_argument("Usage: news_cache_benchmark PYTHON fixture|live THREADS REQUESTS ROUNDS SYMBOL");
        const std::string python = argv[1], mode = argv[2], symbol = argv[6];
        const int concurrency = std::stoi(argv[3]), requests = std::stoi(argv[4]), rounds = std::stoi(argv[5]);
        if ((mode != "fixture" && mode != "live") || concurrency < 1 || concurrency > 32 ||
            requests < concurrency || requests > 512 || rounds < 1 || rounds > 10 || !validStockSymbol(symbol)) {
            throw std::invalid_argument("Invalid benchmark arguments.");
        }
        std::atomic<int> calls{0};
        const auto loader = [&](const std::string& ticker, bool twitter) {
            if (twitter) throw std::runtime_error("This benchmark measures news-only sentiment.");
            ++calls;
            return fetch(python, mode, ticker);
        };
        std::cout << "mode,round,path,threads,requests,provider_calls,mean_ms,median_ms,p95_ms,batch_ms\n";
        for (int round = 1; round <= rounds; ++round) {
            MarketData market({}, false, loader);
            std::cerr << "Round " << round << '/' << rounds << ": warming the news cache\n";
            const auto expected = "Cached: " + market.sentiment(symbol, false);
            for (int phase = 0; phase < 2; ++phase) {
                const bool cached = (round + phase) % 2 == 1;
                const std::string path = cached ? "warm_cache" : "uncached";
                const int before = calls;
                std::cerr << "Round " << round << '/' << rounds << ": " << path << '\n';
                auto measured = measure(concurrency, requests, [&] {
                    if (!cached) return loader(symbol, false);
                    const auto value = market.sentiment(symbol, false);
                    if (value != expected) throw std::runtime_error("Cache returned an unexpected value.");
                    return value;
                });
                const int providerCalls = calls - before;
                if (providerCalls != (cached ? 0 : requests)) throw std::runtime_error("Incorrect cache hit count.");
                report(mode, round, path, concurrency, providerCalls, std::move(measured));
            }
        }
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
