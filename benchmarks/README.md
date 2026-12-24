# Order processing benchmark

For news-sentiment lookup latency, see the separate [cache benchmark](news_cache.md).

These measurements cover the current per-account FIFO scheduler: orders for each account execute in submission order, while different accounts can execute concurrently.

Measured on 2026-12-24 using an Apple M4, macOS 15.7.3, AppleClang 15, a Release build, and MySQL 9.3.0 running locally. The isolated test server used localhost ports 33307/33360, a 128 MiB InnoDB buffer pool, `innodb_flush_log_at_trx_commit=1`, and `sync_binlog=1`. No external APIs or sentiment inference ran during measurement. [results.json](results.json) records the source revision, file hashes, configuration, and summary statistics.

## Workload

Each invocation creates a temporary schema from [schema.sql](../sql/schema.sql), funds the accounts, and opens the workers' database connections. It executes one warmup buy per account, then submits a burst of 2,000 one-share buys distributed round-robin over either 100 accounts or one account. All trades use a stored price of $10.

Each invocation compares one worker with four workers using fresh accounts for each worker count. The reported values below are the median of each metric over six invocations per workload. [results.csv](results.csv) contains all 24 observations, including execution-time percentiles. Odd-numbered rounds run one worker first and the 100-account workload first; even-numbered rounds reverse both orders. The database server remains running between invocations; these are warm-server measurements, with no cold-cache control.

## Results

| Accounts | Workers | Orders/sec | Median total latency (ms) | p95 total latency (ms) | Median execution time (ms) |
| --- | --- | --- | --- | --- | --- |
| 100 | 1 | 1144.911 | 866.436 | 1659.016 | 0.851 |
| 100 | 4 | 4286.168 | 231.935 | 443.142 | 0.910 |
| 1 | 1 | 1174.650 | 845.020 | 1617.711 | 0.832 |
| 1 | 4 | 1178.499 | 848.494 | 1612.940 | 0.830 |

Across the six runs with 100 accounts, one-worker throughput ranged from 973.843 to 1188.650 orders/sec, and four-worker throughput ranged from 4208.758 to 4344.524 orders/sec. The ratio of median throughputs was **3.74x**, and the median of per-run p95 total latencies fell by **73.3%**. With one account, throughput was essentially unchanged (1.003x), as the scheduler permits only one in-flight order per account.

Total latency measures submission through confirmed completion, including queue wait. Execution time starts after dequeue and includes database lock waits, queries, and commit. Throughput covers the submission burst and the time needed to finish every order. Connection setup, warmup, result inspection, and accounting verification are outside the timed region.

Every run verifies that all orders filled, that each account has the expected holdings and balance, and that its transaction count matches. It also checks that each account's preceding order finished before the next one started, in submission order. A failed verification makes the benchmark exit unsuccessfully. All 24 observations passed; the order-processor, market-data, and MySQL integration test suites also passed before measurement.

## Reproduce

Build the application in Release mode, then point the benchmark at a test MySQL server. The database user needs permission to create and drop temporary databases.

```sh
cmake -S . -B build -DCMAKE_BUILD_TYPE=Release
cmake --build build --parallel
export MYSQLX_TEST_URL='mysqlx://test_user:password@127.0.0.1:33060'
for round in 1 2 3 4 5 6; do
    if [ $((round % 2)) -eq 1 ]; then
        ./build/order_benchmark 2000 100 1
        ./build/order_benchmark 2000 1 1
    else
        ./build/order_benchmark 2000 1 4
        ./build/order_benchmark 2000 100 4
    fi
done
```

The optional third argument selects which worker count runs first (`1` or `4`, default `1`); both counts are always measured. Temporary schemas use the `trading_test_*` prefix and are removed on normal completion and handled exceptions. A killed process may leave its test schema behind.

## Interpretation

This benchmark measures a burst of simulated orders against a local database, with sufficient funds and fixed prices. Total latency includes queued work. Hardware, storage, MySQL configuration, account contention, and concurrent activity affect the results. Exchange execution, market-data APIs, and sentiment inference are outside the measured workload.
