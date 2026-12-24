"""Measure the application's news-sentiment cache with concurrent C++ readers."""

import argparse
import contextlib
import csv
import hashlib
import importlib.metadata
import io
import json
import os
from pathlib import Path
import platform
import statistics
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]
HEADLINES = [
    "The company increased revenue and exceeded its earnings forecast.",
    "Strong demand helped the company achieve record profits.",
    "The business raised its annual profit outlook after strong sales.",
    "The company announced a dividend increase following earnings growth.",
    "The company reported a significant loss and falling revenue.",
    "Weak demand forced the company to lower its earnings forecast.",
    "The business warned of declining sales and rising debt.",
    "The company suspended its dividend after a sharp drop in profits.",
]


def fetch(mode, symbol):
    sys.path.insert(0, str(ROOT))
    try:
        with contextlib.ExitStack() as stack:
            if mode == "fixture":
                from unittest.mock import Mock, patch
                response = Mock()
                response.json.return_value = {"articles": [{"title": title} for title in HEADLINES]}
                stack.enter_context(patch.dict(os.environ, {"newsAPI": "fixture", "bearerToken": "fixture"}))
                stack.enter_context(patch("requests.get", return_value=response))
            import sentiment
            value = sentiment.get_sentiment(symbol, False)
        print(f"The sentiment for {symbol} is: {value}")
        return 0
    except Exception as error:
        response = getattr(error, "response", None)
        status = getattr(response, "status_code", None)
        suffix = f" (HTTP {status})" if status is not None else ""
        print(f"Sentiment provider failed: {type(error).__name__}{suffix}", file=sys.stderr)
        return 1


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def benchmark(args):
    build = ROOT / "build/news-cache-benchmark"
    build.mkdir(parents=True, exist_ok=True)
    print("Building the C++ cache benchmark...", flush=True)
    with (build / "build.log").open("w") as log:
        for command in [
            ["cmake", "-S", str(ROOT), "-B", str(build), "-DCMAKE_BUILD_TYPE=Release"],
            ["cmake", "--build", str(build), "--target", "news_cache_benchmark", "--parallel", "4"],
        ]:
            try:
                subprocess.run(command, cwd=ROOT, stdout=log, stderr=subprocess.STDOUT, check=True)
            except subprocess.CalledProcessError:
                raise SystemExit(f"Build failed. See {build / 'build.log'}")
    print(f"Mode: {args.mode}; {args.threads} readers; {args.requests} lookups per path per round; {args.rounds} rounds.", flush=True)
    if args.mode == "fixture":
        print("Fixed headlines, real FinBERT inference, no external API calls.", flush=True)
    else:
        print(f"Live NewsAPI: approximately {args.rounds * (args.requests + 1)} requests, including warmups.", flush=True)
    result = subprocess.run([
        str(build / "news_cache_benchmark"), sys.executable, args.mode,
        str(args.threads), str(args.requests), str(args.rounds), args.symbol,
    ], cwd=ROOT, stdout=subprocess.PIPE, text=True, check=True)
    rows = list(csv.DictReader(io.StringIO(result.stdout)))
    if len(rows) != args.rounds * 2:
        raise RuntimeError("Incomplete benchmark results.")
    summaries = {}
    for path in ["uncached", "warm_cache"]:
        values = [row for row in rows if row["path"] == path]
        if len(values) != args.rounds:
            raise RuntimeError("Missing benchmark rounds.")
        total_requests = sum(int(row["requests"]) for row in values)
        summaries[path] = {
            "lookups": total_requests,
            "provider_calls": sum(int(row["provider_calls"]) for row in values),
            "mean_ms": sum(float(row["mean_ms"]) * int(row["requests"]) for row in values) / total_requests,
            "median_round_median_ms": statistics.median(float(row["median_ms"]) for row in values),
            "median_round_p95_ms": statistics.median(float(row["p95_ms"]) for row in values),
        }
    reduction = 100 * (1 - summaries["warm_cache"]["mean_ms"] / summaries["uncached"]["mean_ms"])
    record = {
        "mode": args.mode, "symbol": args.symbol, "threads": args.threads,
        "requests_per_path_per_round": args.requests, "rounds": args.rounds,
        "warm_cache_hit_rate": 1.0, "background_refresh": False,
        "fixture_headlines": HEADLINES if args.mode == "fixture" else None,
        "network_latency_included": args.mode == "live",
        "timing": "Lookup call through returned sentiment; process startup, model loading and inference included on uncached path.",
        "summaries": summaries, "mean_latency_reduction_percent": reduction,
        "environment": {"python": platform.python_version(), "platform": platform.platform(),
                        "processor": platform.processor(), "logical_cpus": os.cpu_count(),
                        "packages": {name: importlib.metadata.version(name) for name in ["torch", "transformers"]}},
        "model_sha256": digest(ROOT / "models/finetuned-finbert-2/model.safetensors"),
        "source_sha256": {name: digest(ROOT / name) for name in
                           ["market_data.h", "sentiment.py", "benchmarks/news_cache_benchmark.cpp", "benchmarks/news_cache_benchmark.py"]},
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(result.stdout)
    args.output.with_suffix(".json").write_text(json.dumps(record, indent=2) + "\n")
    for path, metrics in summaries.items():
        print(f"{path}: mean {metrics['mean_ms']:.6f} ms; median of round medians {metrics['median_round_median_ms']:.6f} ms")
    print(f"Mean lookup latency reduction: {reduction:.6f}%")
    print(f"Saved {args.output} and {args.output.with_suffix('.json')}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=["fixture", "live"], default="fixture")
    parser.add_argument("--threads", type=int, default=4)
    parser.add_argument("--requests", type=int, default=16)
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--symbol", default="AAPL")
    parser.add_argument("--output", type=Path, default=ROOT / "build/news-cache-benchmark/results.csv")
    parser.add_argument("--fetch", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.fetch:
        return fetch(args.mode, args.symbol)
    if not 1 <= args.threads <= 32 or not args.threads <= args.requests <= 512 or not 1 <= args.rounds <= 10:
        parser.error("Use 1–32 threads, at least one request per thread (up to 512), and 1–10 rounds.")
    benchmark(args)
    return 0


if __name__ == "__main__":
    sys.exit(main())
