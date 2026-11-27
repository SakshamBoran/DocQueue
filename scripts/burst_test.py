"""Burst test: upload N documents at once and measure how the pipeline copes.

For each burst size it uploads that many images in parallel, waits for every
document to finish, then reports latency, queue drain time, throughput and an
estimated cost. Results go to results/ as CSV files and a PNG chart.

Usage:
    python scripts/make_samples.py --count 50
    python scripts/burst_test.py --sizes 10 25 50
    python scripts/burst_test.py --api http://localhost:8000/api --sizes 10   # local mock
"""

import argparse
import csv
import glob
import json
import os
import statistics
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

# Approximate public on-demand prices (USD) used only for the cost estimate.
# Check https://aws.amazon.com/pricing/ for current figures in your region.
PRICE = {
    "lambda_gb_second": 0.0000166667,   # x86
    "lambda_request": 0.20 / 1_000_000,
    "sqs_request": 0.40 / 1_000_000,
    "ddb_write": 1.25 / 1_000_000,      # on-demand write request units
    "ddb_read": 0.25 / 1_000_000,
    "s3_put": 0.005 / 1000,
    "s3_get": 0.0004 / 1000,
    "api_request": 1.00 / 1_000_000,    # HTTP API
}
WORKER_MEMORY_GB = 1.0


def http(method, url, body=None, headers=None, raw=None):
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    req = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    with urllib.request.urlopen(req, timeout=60) as res:
        payload = res.read()
        return json.loads(payload) if payload and res.headers.get_content_type() == "application/json" else None


def parse(ts):
    return datetime.fromisoformat(ts.replace("Z", "+00:00")) if ts else None


def upload_one(api, path):
    with open(path, "rb") as f:
        data = f.read()
    link = http("POST", f"{api}/upload-url",
                {"filename": os.path.basename(path), "contentType": "image/png", "size": len(data)},
                {"content-type": "application/json"})
    http("PUT", link["uploadUrl"], raw=data, headers={"Content-Type": "image/png"})
    return link["docId"]


def wait_for(api, doc_ids, timeout_s):
    pending, results = set(doc_ids), {}
    deadline = time.time() + timeout_s
    while pending and time.time() < deadline:
        for doc_id in list(pending):
            doc = http("GET", f"{api}/documents/{doc_id}")
            if doc["status"] in ("DONE", "FAILED"):
                results[doc_id] = doc
                pending.discard(doc_id)
        if pending:
            time.sleep(2)
    for doc_id in pending:
        results[doc_id] = {"docId": doc_id, "status": "TIMEOUT"}
    return results


def percentile(values, p):
    if not values:
        return None
    values = sorted(values)
    k = max(0, min(len(values) - 1, round(p / 100 * (len(values) - 1))))
    return values[k]


def run_burst(api, files, size, timeout_s, out_dir):
    batch = (files * (size // len(files) + 1))[:size]
    print(f"\n=== Burst of {size} documents ===")
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=min(size, 25)) as pool:
        doc_ids = list(pool.map(lambda p: upload_one(api, p), batch))
    print(f"uploaded in {time.time() - t0:.1f} s, waiting for processing…")
    results = wait_for(api, doc_ids, timeout_s)

    rows, latencies, waits, ocr_ms, run_s = [], [], [], [], []
    uploaded, processed = [], []
    for doc in results.values():
        up, st, done = parse(doc.get("uploadedAt")), parse(doc.get("startedAt")), parse(doc.get("processedAt"))
        latency = (done - up).total_seconds() if up and done else None
        wait = (st - up).total_seconds() if up and st else None
        rows.append({"docId": doc["docId"], "status": doc["status"], "attempts": doc.get("attempts"),
                     "queue_wait_s": wait, "ocr_ms": doc.get("ocrMs"), "end_to_end_s": latency})
        if doc["status"] == "DONE":
            latencies.append(latency)
            waits.append(wait)
            ocr_ms.append(doc.get("ocrMs") or 0)
            run_s.append((done - st).total_seconds())
            uploaded.append(up)
            processed.append(done)

    done_n = len(latencies)
    drain_s = (max(processed) - min(uploaded)).total_seconds() if done_n else None
    gb_s = sum(run_s) * WORKER_MEMORY_GB
    cost = (gb_s * PRICE["lambda_gb_second"]
            + size * (PRICE["lambda_request"] + 3 * PRICE["sqs_request"] + 3 * PRICE["ddb_write"]
                      + PRICE["s3_put"] + PRICE["s3_get"] + PRICE["api_request"]))
    summary = {
        "size": size, "done": done_n, "failed_or_timeout": size - done_n,
        "p50_s": percentile(latencies, 50), "p95_s": percentile(latencies, 95),
        "max_s": max(latencies) if latencies else None,
        "avg_queue_wait_s": statistics.mean(waits) if waits else None,
        "avg_ocr_ms": statistics.mean(ocr_ms) if ocr_ms else None,
        "drain_s": drain_s,
        "throughput_per_min": (done_n / drain_s * 60) if drain_s else None,
        "est_cost_usd": cost, "est_cost_per_1000_usd": cost / size * 1000,
    }

    with open(os.path.join(out_dir, f"burst_{size}.csv"), "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)

    fmt = lambda v, d=2: "–" if v is None else f"{v:.{d}f}"  # noqa: E731
    print(f"done {done_n}/{size}  p50 {fmt(summary['p50_s'])} s  p95 {fmt(summary['p95_s'])} s  "
          f"drain {fmt(summary['drain_s'], 1)} s  throughput {fmt(summary['throughput_per_min'], 1)}/min  "
          f"cost/1000 ≈ ${fmt(summary['est_cost_per_1000_usd'], 4)}")
    return summary


def plot(summaries, out_dir):
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError:
        print("matplotlib not installed; skipping chart (pip install matplotlib)")
        return
    sizes = [s["size"] for s in summaries]
    fig, (a, b) = plt.subplots(1, 2, figsize=(11, 4.2))
    a.plot(sizes, [s["p50_s"] for s in summaries], marker="o", label="p50 latency")
    a.plot(sizes, [s["p95_s"] for s in summaries], marker="o", label="p95 latency")
    a.plot(sizes, [s["drain_s"] for s in summaries], marker="o", label="queue drain time")
    a.set_xlabel("documents uploaded at once")
    a.set_ylabel("seconds")
    a.set_title("Latency under burst load")
    a.legend()
    a.grid(alpha=0.3)
    b.bar([str(s) for s in sizes], [s["throughput_per_min"] or 0 for s in summaries], color="#1f4e8c")
    b.set_xlabel("documents uploaded at once")
    b.set_ylabel("documents per minute")
    b.set_title("Throughput")
    b.grid(axis="y", alpha=0.3)
    fig.tight_layout()
    path = os.path.join(out_dir, "burst_results.png")
    fig.savefig(path, dpi=150)
    print(f"chart: {path}")


def resolve_api(args):
    if args.api:
        return args.api.rstrip("/")
    from common import stack_outputs
    return stack_outputs(args.stack, args.region)["ApiUrl"].rstrip("/")


def main():
    parser = argparse.ArgumentParser(description="Burst-load test for the pipeline")
    parser.add_argument("--api", help="API base URL (default: read from the stack)")
    parser.add_argument("--stack", default="docqueue")
    parser.add_argument("--region", default="ap-southeast-2")
    parser.add_argument("--sizes", type=int, nargs="+", default=[10, 25, 50])
    parser.add_argument("--samples", default="sample_docs")
    parser.add_argument("--timeout", type=int, default=600, help="seconds to wait per burst")
    parser.add_argument("--out", default="results")
    args = parser.parse_args()

    files = sorted(glob.glob(os.path.join(args.samples, "*.png")))
    if not files:
        raise SystemExit("No sample images. Run: python scripts/make_samples.py --count 50")
    os.makedirs(args.out, exist_ok=True)

    api = resolve_api(args)
    summaries = [run_burst(api, files, size, args.timeout, args.out) for size in args.sizes]

    with open(os.path.join(args.out, "summary.csv"), "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(summaries[0].keys()))
        writer.writeheader()
        writer.writerows(summaries)
    print(f"\nsummary: {os.path.join(args.out, 'summary.csv')}")
    plot(summaries, args.out)


if __name__ == "__main__":
    main()
