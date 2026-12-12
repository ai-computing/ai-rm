"""Closed-loop comparison on the toy queue simulator, with a common exogenous random stream."""
import argparse
import json
from pathlib import Path
import random

from examples.pretrain import simulate
from rm_decision.transformer import Replay


def arena(model, count=512, seed=78):
    rng = random.Random(f"random-policy-{seed}")  # independent of the environment stream
    dt = Replay(model)

    def learned(row):
        choice = dt.step(row, simulate_action=True)["recommendation"]
        return next(i for i, item in enumerate(row["candidates"]) if item["id"] == choice)

    def queue(row):
        return min(range(2), key=lambda i: row["candidates"][i]["queue"])

    def simulator_cost(row):
        # Privileged baseline: knows this simulator's exact queue cost but not future noise.
        def estimate(i):
            item = row["candidates"][i]
            return 1000 * row["input_tokens"] / item["prefill_tokens_s"] + 55 * item["queue"]
        return min(range(2), key=estimate)

    results = {}
    for label, policy in [("random", lambda _: rng.randrange(2)), ("shortest_queue", queue),
                          ("simulator_cost", simulator_cost), ("mixed_demonstrator", None), ("decision_transformer", learned)]:
        rows = list(simulate(count, seed, policy))
        times = sorted(row["outcome"]["ttft_ms"] for row in rows)
        results[label] = dict(misses=sum(t > 400 for t in times), p90_ms=times[(count * 9 - 1) // 10])
    return dict(environment="synthetic queue only", steps=count, seed=seed, results=results)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("checkpoint", type=Path)
    args = parser.parse_args()
    print(json.dumps(arena(json.loads(args.checkpoint.read_text())), indent=2))
