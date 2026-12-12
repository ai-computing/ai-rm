"""Toy queue environment. Generate a reproducible, openly trainable initialization."""
import argparse
import json
import random
from pathlib import Path

from rm_decision.transformer import fit, ordered, Replay


def simulate(count, seed, policy=None):
    rng = random.Random(seed)
    backlog = [0, 0]
    for i in range(count):
        now = 10000 * (i + 1)
        if i % 8 == 0:
            backlog = [rng.randrange(9), rng.randrange(9)]
        length = rng.choice([128, 512, 1024, 2048])
        speeds = [rng.choice([4500, 8000]) for _ in backlog]
        items = [dict(id=f"replica-{j}", eligible=True, sample_ms=now - 50, queue=q,
                      running=min(12, q + 1), kv_fraction=min(1, q / 12), prefix_tokens=0,
                      prefill_tokens_s=speeds[j]) for j, q in enumerate(backlog)]
        costs = [length * 1000 / speeds[j] + 55 * q for j, q in enumerate(backlog)]
        # Mix a queue-aware demonstrator with exploratory actions.
        pick = rng.randrange(2) if rng.random() < 0.35 else int(costs[1] < costs[0])
        row = dict(schema="ai-rm/routing/v1", source="synthetic", pool="queue-sim", model="sim-model",
                   role="serve", request_id=f"{seed}-{i}", at_ms=now, input_tokens=length, ttft_slo_ms=400,
                   candidates=items, selected=items[pick]["id"])
        if policy is not None:
            pick = policy(row)
        ttft = max(1, round(costs[pick] + rng.gauss(0, 35)))
        selected = items[pick]["id"]
        row["selected"] = selected
        row["outcome"] = dict(endpoint=selected, at_ms=now + ttft, status="ok", ttft_ms=ttft)
        yield row
        backlog[pick] += 2
        backlog = [max(0, q - rng.randrange(3)) for q in backlog]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    model = fit(list(simulate(4096, 76)))
    replay = Replay(model)
    holdout = list(simulate(512, 77))
    matches = sum(replay.step(row)["recommendation"] == row["selected"] for row in ordered(holdout))
    print(f"Action agreement with mixed demonstrator: {matches}/{len(holdout)}")
    with args.output.open("x") as f:
        json.dump(model, f, allow_nan=False)
