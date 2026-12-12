"""Randomized probes against two dedicated loopback vLLM replicas, prefix caching disabled."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import http.client
import json
import random
import time
import uuid
from pathlib import Path

from .model import TRACE, candidates, check, number, target


def ms():
    return time.time_ns() // 1_000_000


def request(port, path, body=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=60)
    try:
        if body is None:
            conn.request("GET", path)
        else:
            conn.request("POST", path, json.dumps(body), {"Content-Type": "application/json"})
        response = conn.getresponse()
        check(response.status == 200, f"{path}: HTTP {response.status}")
        if path == "/v1/completions":
            return first_text(response)
        return response.read().decode()
    finally:
        conn.close()


def first_text(response):
    first = None
    for line in response:
        if not line.startswith(b"data:"):
            continue
        raw = line[5:].strip()
        if raw == b"[DONE]":
            check(first is not None, "no visible completion")
            return first
        chunk = json.loads(raw)
        check("error" not in chunk, "stream error")
        if first is None and chunk.get("choices") and chunk["choices"][0].get("text"):
            first = time.perf_counter()
    raise ValueError("incomplete stream")


def metrics(raw):
    names = {"vllm:num_requests_waiting": "queue", "vllm:num_requests_running": "running",
             "vllm:kv_cache_usage_perc": "kv_fraction", "vllm:gpu_cache_usage_perc": "kv_fraction"}
    result = {}
    for line in raw.splitlines():
        key = line.split("{", 1)[0].split(" ", 1)[0]
        if key not in names:
            continue
        field = names[key]
        check(field not in result, "expected one engine per metrics endpoint")
        value = float(line.rsplit(None, 1)[1])
        if field != "kv_fraction":
            check(value.is_integer(), "invalid request count")
            value = int(value)
        result[field] = value
    check(len(result) == 3, "missing vLLM queue, running or KV gauge")
    return result


def probe(args, task):
    length, chosen, seed = task
    pool = []
    for index, port in enumerate(args.ports):
        stamp = ms()
        pool.append(dict(id=f"replica-{index}", eligible=True, sample_ms=stamp, prefix_tokens=0,
                         prefill_tokens_s=args.speed, **metrics(request(port, "/metrics"))))
    payload = dict(model=args.model, prompt=seed[:length], stream=True, max_tokens=args.output_tokens,
                   temperature=0, ignore_eos=True)
    selected = pool[chosen]["id"]
    row = dict(schema=TRACE, source="probe", request_id=uuid.uuid4().hex, at_ms=ms(),
               pool=args.pool, model=args.model, role="serve", input_tokens=length,
               ttft_slo_ms=args.slo, candidates=pool, selected=selected, propensity=0.5)
    candidates(row)
    start = time.perf_counter()
    try:
        first = request(args.ports[chosen], "/v1/completions", payload)
    except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError):
        row["outcome"] = dict(endpoint=selected, at_ms=ms(), status="error")
    else:
        row["outcome"] = dict(endpoint=selected, at_ms=ms(), status="ok", ttft_ms=(first - start) * 1000)
    target(row)
    return row


def collect(args):
    check(len(set(args.ports)) == 2 and all(1 <= p <= 65535 for p in args.ports), "two distinct local ports required")
    number(args.count, 1, 100000, True)
    number(args.concurrency, 1, 64, True)
    number(args.output_tokens, 1, 512, True)
    number(args.slo, 1, 10**7)
    number(args.speed, 0.001, 10**10)
    check(not args.out.exists(), "choose a new trace file")
    # The same prompt token IDs run on either replica. The lab disables prefix reuse.
    payload = dict(model=args.model, prompt=" Explain the purpose of a scheduler." * 512)
    tokens = [json.loads(request(port, "/tokenize", payload))["tokens"] for port in args.ports]
    check(tokens[0] == tokens[1] and len(tokens[0]) >= 2048, "incompatible tokenizers or short prompt")
    for port in args.ports:
        request(port, "/v1/completions", dict(model=args.model, prompt=tokens[0][:128],
                                              max_tokens=8, stream=True, ignore_eos=True))
    rng = random.Random(args.seed)
    tasks = ((rng.choice([128, 512, 1024, 2048]), rng.randrange(2), tokens[0]) for _ in range(args.count))
    failures = 0
    with args.out.open("x", encoding="utf-8") as f, ThreadPoolExecutor(args.concurrency) as executor:
        for row in executor.map(lambda task: probe(args, task), tasks):
            failures += row["outcome"]["status"] == "error"
            print(json.dumps(row), file=f, flush=True)
    print(json.dumps({"probes": args.count, "errors": failures, "concurrency": args.concurrency}))
    return int(failures > 0)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--ports", type=int, nargs=2, default=[8000, 8001])
    p.add_argument("--model", required=True)
    p.add_argument("--pool", required=True)
    p.add_argument("--speed", required=True, type=float, help="fixed prefill tokens/s reference per replica")
    p.add_argument("--slo", required=True, type=float, help="first text deadline in ms")
    p.add_argument("--out", required=True, type=Path)
    p.add_argument("--count", type=int, default=128)
    p.add_argument("--concurrency", type=int, default=2)
    p.add_argument("--seed", type=int, default=74)
    p.add_argument("--output-tokens", type=int, default=32)
    try:
        return collect(p.parse_args())
    except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError) as exc:
        p.error(str(exc))


if __name__ == "__main__":
    raise SystemExit(main())
