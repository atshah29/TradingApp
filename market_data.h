#pragma once

#include "database.h"

#include <chrono>
#include <condition_variable>
#include <functional>
#include <mutex>
#include <string>
#include <thread>
#include <unordered_map>
#include <utility>
#include <vector>

class MarketData {
public:
    using SentimentLoader = std::function<std::string(const std::string&, bool)>;

    MarketData(std::vector<std::string> symbols, bool enabled,
               SentimentLoader loader = Database::getSentiment) : loader_(std::move(loader)) {
        if (!enabled) return;
        worker_ = std::thread([this, symbols = std::move(symbols)] {
            try { Database::updateStockPrices(); }
            catch (const std::exception& error) { setError(error.what()); }
            while (true) {
                for (const auto& symbol : symbols) {
                    {
                        std::lock_guard<std::mutex> lock(mutex_);
                        if (stopping_) return;
                    }
                    try {
                        auto value = loader_(symbol, false);
                        std::lock_guard<std::mutex> lock(mutex_);
                        cache_[symbol] = std::move(value);
                    } catch (const std::exception& error) { setError(error.what()); }
                }
                std::unique_lock<std::mutex> lock(mutex_);
                if (wake_.wait_for(lock, std::chrono::minutes(2), [this] { return stopping_; })) return;
            }
        });
    }
    ~MarketData() {
        {
            std::lock_guard<std::mutex> lock(mutex_);
            stopping_ = true;
        }
        wake_.notify_all();
        if (worker_.joinable()) worker_.join();
    }
    std::string sentiment(const std::string& symbol, bool twitter) {
        if (!twitter) {
            std::lock_guard<std::mutex> lock(mutex_);
            auto found = cache_.find(symbol);
            if (found != cache_.end()) return "Cached: " + found->second;
        }
        auto value = loader_(symbol, twitter);
        if (!twitter) {
            std::lock_guard<std::mutex> lock(mutex_);
            cache_[symbol] = value;
        }
        return value;
    }
    std::string lastError() {
        std::lock_guard<std::mutex> lock(mutex_);
        return error_;
    }
private:
    void setError(std::string error) {
        std::lock_guard<std::mutex> lock(mutex_);
        error_ = std::move(error);
    }
    SentimentLoader loader_;
    std::mutex mutex_;
    std::condition_variable wake_;
    std::unordered_map<std::string, std::string> cache_;
    std::string error_;
    bool stopping_ = false;
    std::thread worker_;
};

