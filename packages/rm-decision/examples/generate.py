"""Synthetic decisions with noisy queue, memory and prefill effects. No hardware results."""
import json
import random
import sys
from pathlib import Path


def traces(start, count, seed):
    rng = random.Random(seed)
    for i in range(start, start + count):
        now = i * 10000
        length = rng.choice([128, 512, 1024, 2048])
        items = [dict(id=name, eligible=True, sample_ms=now - 50, queue=rng.randrange(9),
                      running=rng.randrange(12), kv_fraction=round(rng.random(), 3),
                      prefix_tokens=rng.choice([0, length // 2]), prefill_tokens_s=speed)
                 for name, speed in [("a", 5000), ("b", 3500)]]
        pick = min(items, key=lambda x: x["queue"] + 4 * x["kv_fraction"])
        work = (length - pick["prefix_tokens"]) * 1000 / pick["prefill_tokens_s"]
        ttft = max(1, round(work + 42 * pick["queue"] + 13 * pick["running"]
                            + 180 * pick["kv_fraction"] ** 2 + rng.gauss(0, 45)))
        yield dict(schema="ai-rm/routing/v1", source="synthetic", request_id=str(i), at_ms=now,
                   pool="demo", model="sim-model", role="serve", input_tokens=length, ttft_slo_ms=400,
                   selected=pick["id"], candidates=items,
                   outcome=dict(endpoint=pick["id"], at_ms=now + ttft, status="ok", ttft_ms=ttft))


if __name__ == "__main__":
    root = Path(sys.argv[1])
    root.mkdir(parents=True, exist_ok=True)
    for name, data in [("train", traces(1, 1024, 74)), ("test", traces(1025, 256, 75))]:
        with (root / (name + ".jsonl")).open("x") as stream:
            for row in data:
                print(json.dumps(row), file=stream)
