#include "order_processor.h"

#include <atomic>
#include <iostream>
#include <set>

namespace {
void check(bool condition, const char* message) {
    if (!condition) throw std::runtime_error(message);
}

template<class F> void mustThrow(F action) {
    bool threw = false;
    try { action(); } catch (const std::exception&) { threw = true; }
    check(threw, "Expected an exception");
}

void concurrentProducers() {
    std::mutex mutex;
    std::set<std::uint64_t> executed;
    std::atomic<int> factories{0};
    std::atomic<bool> duplicate{false};
    OrderProcessor processor(4, [&] {
        ++factories;
        const auto owner = std::this_thread::get_id();
        return [&, owner](const Order& order) {
            check(owner == std::this_thread::get_id(), "Executor changed threads");
            std::lock_guard<std::mutex> lock(mutex);
            if (!executed.insert(order.id).second) duplicate = true;
        };
    });
    std::vector<std::thread> producers;
    for (int user = 1; user <= 4; ++user) {
        producers.emplace_back([&, user] {
            for (int i = 0; i < 250; ++i) processor.submit(user, "TEST", 1, OrderSide::Buy);
        });
    }
    for (auto& producer : producers) producer.join();
    processor.shutdown();
    processor.shutdown();
    check(factories == 4 && executed.size() == 1000 && !duplicate, "Lost or duplicate orders");
    for (int user = 1; user <= 4; ++user) {
        const auto results = processor.ordersFor(user);
        check(results.size() == 250, "Order ownership filter failed");
        for (const auto& result : results) {
            check(result.status == OrderStatus::Filled, "Execution failed");
            check(result.submitted <= result.started && result.started <= result.finished, "Invalid timestamps");
        }
    }
    check(processor.ordersFor(99).empty(), "Exposed another user's orders");
    mustThrow([&] { processor.submit(1, "TEST", 1, OrderSide::Buy); });
}

void statusesAndFailures() {
    std::promise<void> release, started;
    auto gate = release.get_future().share();
    auto running = started.get_future();
    OrderProcessor processor(1, [&] {
        return [&, gate](const Order& order) {
            if (order.symbol == "WAIT") { started.set_value(); gate.wait(); }
            if (order.symbol == "REJECT") throw OrderRejected("Insufficient funds.");
            if (order.symbol == "FAIL") throw std::runtime_error("Database disconnected.");
            if (order.symbol == "OTHER") throw 42;
        };
    });
    mustThrow([&] { processor.submit(1, "TEST", 0, OrderSide::Buy); });
    mustThrow([&] { processor.submit(0, "TEST", 1, OrderSide::Buy); });
    mustThrow([&] { processor.submit(1, "TEST;pwd", 1, OrderSide::Buy); });
    mustThrow([&] { processor.submit(1, "TEST", 1, static_cast<OrderSide>(9)); });
    processor.submit(1, "WAIT", 1, OrderSide::Buy);
    const bool woke = running.wait_for(std::chrono::seconds(5)) == std::future_status::ready;
    processor.submit(1, "REJECT", 1, OrderSide::Sell);
    const auto snapshot = processor.ordersFor(1);
    release.set_value();
    check(woke, "Sleeping worker did not wake");
    check(snapshot[0].status == OrderStatus::Processing && snapshot[1].status == OrderStatus::Pending,
          "Pending/processing status failed");
    processor.submit(1, "FAIL", 1, OrderSide::Buy);
    processor.submit(1, "OTHER", 1, OrderSide::Buy);
    processor.submit(1, "TEST", 1, OrderSide::Buy);
    processor.waitIdle();
    const auto results = processor.ordersFor(1);
    check(results[1].status == OrderStatus::Rejected && results[1].reason == "Insufficient funds.", "Missing rejection");
    check(results[2].status == OrderStatus::Failed && !results[2].reason.empty(), "Missing failure");
    check(results[3].status == OrderStatus::Failed, "Uncaught nonstandard exception");
    check(results[4].status == OrderStatus::Filled, "Worker stopped after an error");
}

void parallelExecution() {
    std::mutex mutex;
    std::condition_variable ready;
    int active = 0;
    std::promise<void> release;
    auto gate = release.get_future().share();
    OrderProcessor processor(4, [&] {
        return [&, gate](const Order&) {
            {
                std::lock_guard<std::mutex> lock(mutex);
                ++active;
            }
            ready.notify_one();
            gate.wait();
        };
    });
    for (int i = 0; i < 4; ++i) processor.submit(i + 1, "TEST", 1, OrderSide::Buy);
    std::unique_lock<std::mutex> lock(mutex);
    const bool parallel = ready.wait_for(lock, std::chrono::seconds(5), [&] { return active == 4; });
    lock.unlock();
    release.set_value();
    processor.shutdown();
    check(parallel, "Queue lock was held during execution");
}

void accountOrderingAndDrain() {
    std::promise<void> release, started, otherAccount;
    const auto gate = release.get_future().share();
    auto running = started.get_future();
    auto independent = otherAccount.get_future();
    std::vector<std::uint64_t> executionOrder;
    std::mutex observed;
    OrderProcessor processor(4, [&] {
        return [&, gate](const Order& order) {
            if (order.userID == 2) { otherAccount.set_value(); return; }
            {
                std::lock_guard<std::mutex> lock(observed);
                executionOrder.push_back(order.id);
            }
            if (order.quantity == 1) { started.set_value(); gate.wait(); }
            if (order.quantity == 2) throw OrderRejected("Rejected for test.");
            if (order.quantity == 3) throw std::runtime_error("Failed for test.");
            if (order.quantity == 4) throw 42;
        };
    });
    std::vector<std::uint64_t> submitted;
    submitted.push_back(processor.submit(1, "TEST", 1, OrderSide::Buy));
    const bool firstStarted = running.wait_for(std::chrono::seconds(5)) == std::future_status::ready;
    for (int quantity = 2; quantity <= 30; ++quantity) {
        submitted.push_back(processor.submit(1, "TEST", quantity, OrderSide::Buy));
    }
    processor.submit(2, "TEST", 1, OrderSide::Buy);
    const bool otherRan = independent.wait_for(std::chrono::seconds(5)) == std::future_status::ready;
    const auto blocked = processor.ordersFor(1);
    auto idle = std::async(std::launch::async, [&] { processor.waitIdle(); });
    const bool idleReturnedEarly = idle.wait_for(std::chrono::milliseconds(50)) == std::future_status::ready;
    auto closing = std::async(std::launch::async, [&] { processor.shutdown(); });
    release.set_value();
    closing.get();
    idle.get();

    check(firstStarted && otherRan, "Busy account blocked another account");
    check(!idleReturnedEarly, "waitIdle ignored an active account's backlog");
    check(blocked.front().status == OrderStatus::Processing, "First order was not processing");
    for (std::size_t i = 1; i < blocked.size(); ++i) {
        check(blocked[i].status == OrderStatus::Pending, "Same-account order overtook a blocked predecessor");
    }
    check(executionOrder == submitted, "Account execution order changed or shutdown lost orders");
    const auto completed = processor.ordersFor(1);
    check(completed[1].status == OrderStatus::Rejected, "Missing business rejection");
    check(completed[2].status == OrderStatus::Failed && completed[3].status == OrderStatus::Failed,
          "Missing execution failure");
    for (std::size_t i = 1; i < completed.size(); ++i) {
        check(completed[i - 1].finished <= completed[i].started, "Same-account executions overlapped");
    }
    check(completed.back().status == OrderStatus::Filled, "Failure stranded the account backlog");
}

void concurrentAccountSubmissions() {
    std::vector<std::uint64_t> executionOrder;
    std::mutex observed;
    OrderProcessor processor(4, [&] {
        return [&](const Order& order) {
            std::lock_guard<std::mutex> lock(observed);
            executionOrder.push_back(order.id);
        };
    });
    std::vector<std::thread> producers;
    for (int i = 0; i < 4; ++i) {
        producers.emplace_back([&] {
            for (int j = 0; j < 100; ++j) processor.submit(1, "TEST", 1, OrderSide::Buy);
        });
    }
    for (auto& producer : producers) producer.join();
    processor.waitIdle();
    processor.submit(1, "TEST", 1, OrderSide::Buy);
    processor.shutdown();
    const auto results = processor.ordersFor(1);
    check(results.size() == 401 && executionOrder.size() == results.size(), "Lost concurrent submissions");
    for (std::size_t i = 0; i < results.size(); ++i) {
        check(executionOrder[i] == results[i].order.id, "Concurrent account submissions executed out of order");
        check(results[i].status == OrderStatus::Filled, "Account was not reusable after becoming idle");
        if (i > 0) check(results[i - 1].finished <= results[i].started, "Account executions overlapped");
    }
}

void shutdownRace() {
    std::atomic<int> executed{0}, accepted{0};
    OrderProcessor processor(4, [&] {
        return [&](const Order&) { ++executed; };
    });
    std::thread producer([&] {
        for (int i = 0; i < 1000; ++i) {
            try { processor.submit(1, "TEST", 1, OrderSide::Buy); ++accepted; }
            catch (const std::runtime_error&) { break; }
        }
    });
    std::thread closer([&] { processor.shutdown(); });
    processor.shutdown();
    closer.join();
    producer.join();
    check(executed == accepted, "Shutdown lost an accepted order");
}
}

int main() {
    try {
        concurrentProducers();
        statusesAndFailures();
        parallelExecution();
        shutdownRace();
        accountOrderingAndDrain();
        concurrentAccountSubmissions();
        mustThrow([] { OrderProcessor processor(0, [] { return OrderProcessor::Executor{}; }); });
        mustThrow([] {
            std::atomic<int> count{0};
            OrderProcessor processor(4, [&]() -> OrderProcessor::Executor {
                if (++count == 2) throw std::runtime_error("Connection failed");
                return [](const Order&) {};
            });
        });
        std::cout << "Order processor tests passed\n";
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
