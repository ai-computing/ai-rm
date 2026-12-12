"""Paired comparisons on the synthetic queue. Lower is better for both metrics."""
import argparse
import hashlib
import json
from pathlib import Path
from statistics import mean

from examples.arena import arena
from rm_decision.transformer import HORIZON


def paired(runs, comparator, metric):
    deltas = [r["decision_transformer"][metric] - r[comparator][metric] for r in runs]
    return dict(mean_delta=mean(deltas), wins=sum(x < 0 for x in deltas), ties=deltas.count(0),
                losses=sum(x > 0 for x in deltas))


def compare(raw, seeds, steps):
    if len(seeds) < 2 or len(set(seeds)) != len(seeds):
        raise ValueError("supply at least two distinct evaluation seeds")
    if steps <= 0 or steps % HORIZON:
        raise ValueError(f"each trial needs a positive multiple of {HORIZON} steps")
    if set(seeds) & {76, 77}:
        raise ValueError("seeds 76 and 77 are reserved for pretraining and agreement checks")
    model = json.loads(raw)
    trials = [arena(model, steps, seed) for seed in seeds]
    runs = [trial["results"] for trial in trials]
    metrics = ("misses", "p90_ms")
    averages = {label: {m: mean(r[label][m] for r in runs) for m in metrics} for label in runs[0]}
    comparisons = {label: {m: paired(runs, label, m) for m in metrics}
                   for label in averages if label != "decision_transformer"}
    return dict(schema="ai-rm/queue-comparison/v1", checkpoint_sha256=hashlib.sha256(raw).hexdigest(),
                environment="synthetic queue only", deadline_ms=400, steps_per_seed=steps,
                mean_per_seed=averages, dt_minus_baseline=comparisons, trials=trials)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("checkpoint", type=Path)
    parser.add_argument("--seeds", type=int, nargs="+", default=list(range(78, 90)))
    parser.add_argument("--steps", type=int, default=512)
    args = parser.parse_args()
    print(json.dumps(compare(args.checkpoint.read_bytes(), args.seeds, args.steps), indent=2))
