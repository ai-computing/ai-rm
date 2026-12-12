"""Two-action, return-conditioned causal policy. Independent PyTorch implementation."""
import math

import torch
from torch import nn

from .model import candidates, check, scope, target

SCHEMA = "ai-rm/decision-transformer/v1"
HORIZON = 8
WIDTH = 32


class Policy(nn.Module):
    def __init__(self):
        super().__init__()
        self.state = nn.Linear(10, WIDTH)
        self.goal = nn.Linear(1, WIDTH)
        self.action = nn.Embedding(2, WIDTH)
        self.position = nn.Embedding(HORIZON, WIDTH)
        layer = nn.TransformerEncoderLayer(WIDTH, 4, 64, dropout=0.0, activation="gelu", batch_first=True)
        self.encoder = nn.TransformerEncoder(layer, 2)
        self.head = nn.Linear(WIDTH, 2)

    def forward(self, states, actions, goals):
        steps = states.shape[1]
        pos = self.position(torch.arange(steps, device=states.device))
        tokens = torch.stack((self.goal(goals.unsqueeze(-1)), self.state(states), self.action(actions)), 2)
        tokens = (tokens + pos[:, None, :]).flatten(1, 2)
        mask = torch.ones((steps * 3, steps * 3), dtype=torch.bool, device=states.device).triu(1)
        # Predict from the state token, strictly before seeing this step's action.
        return self.head(self.encoder(tokens, mask=mask)[:, 1::3])


def observation(row):
    xs = candidates(row)
    ids = sorted(xs)
    check(len(ids) == 2 and len(row["candidates"]) == 2, "DT requires two eligible replicas")
    return ids, list(xs[ids[0]][1:] + xs[ids[1]][1:])


def ordered(rows):
    return sorted(rows, key=lambda r: (r["at_ms"], r["request_id"]))


def trajectories(rows):
    """Each episode has eight steps. Exclude incomplete tails from fitting."""
    data = ordered(rows)
    states, actions, returns = [], [], []
    ids = observation(data[0])[0]
    for start in range(0, len(data) - HORIZON + 1, HORIZON):
        episode = data[start:start + HORIZON]
        observations = [observation(row) for row in episode]
        check(all(pair == ids for pair, _ in observations), "replica identity changed")
        states.append([x for _, x in observations])
        actions.append([ids.index(r["selected"]) for r in episode])
        rewards = [1 - target(r) for r in episode]
        returns.append([sum(rewards[t:]) / HORIZON for t in range(HORIZON)])
    check(len(states) >= 4, "need at least four complete episodes")
    return ids, torch.tensor(states), torch.tensor(actions), torch.tensor(returns)


def load(model):
    check(model["schema"] == SCHEMA, "incompatible DT checkpoint")
    net = Policy()
    params = {k: torch.tensor(v, dtype=torch.float32) for k, v in model["parameters"].items()}
    check(all(torch.isfinite(v).all().item() for v in params.values()), "nonfinite DT weights")
    net.load_state_dict(params, strict=True)
    return net.eval()


def fit(rows, initial=None, epochs=20):
    torch.set_num_threads(1)
    torch.manual_seed(76)
    ids, states, actions, returns = trajectories(rows)
    # The two ordinal slots represent interchangeable replicas. Mirror each episode.
    states = torch.cat((states, states.roll(5, dims=-1)))
    actions = torch.cat((actions, 1 - actions))
    returns = torch.cat((returns, returns))
    net = (load(initial) if initial else Policy()).train()
    opt = torch.optim.AdamW(net.parameters(), lr=0.0003 if initial else 0.001)
    for _ in range(epochs):
        for batch in torch.randperm(len(states)).split(32):
            logits = net(states[batch], actions[batch], returns[batch])
            loss = nn.functional.cross_entropy(logits.flatten(0, 1), actions[batch].flatten())
            opt.zero_grad(set_to_none=True)
            loss.backward()
            nn.utils.clip_grad_norm_(net.parameters(), 1.0, error_if_nonfinite=True)
            opt.step()
    return dict(schema=SCHEMA, scope=scope(rows[0]), replicas=ids,
                trained_until_ms=max(r["outcome"]["at_ms"] for r in rows),
                episodes=len(states) // 2, fine_tuned=initial is not None,
                parameters={k: v.detach().tolist() for k, v in net.state_dict().items()})


class Replay:
    """Append observed actions only *after* making the prediction. Never inspect outcomes."""
    def __init__(self, model):
        torch.set_num_threads(1)
        self.model, self.net = model, load(model)
        self.states, self.actions = [], []
        self.last = None

    @torch.inference_mode()
    def step(self, row, *, simulate_action=False):
        ids, state = observation(row)
        check(scope(row) == self.model["scope"] and ids == self.model["replicas"], "DT scope mismatch")
        key = (row["at_ms"], row["request_id"])
        check(self.last is None or key > self.last, "unordered DT steps")
        self.last = key
        if len(self.states) == HORIZON:
            self.states, self.actions = [], []
        self.states.append(state)
        # Ask for all remaining deadlines to be met. No logged future returns at inference.
        goals = [(HORIZON - i) / HORIZON for i in range(len(self.states))]
        logits = self.net(torch.tensor([self.states]), torch.tensor([self.actions + [0]]),
                          torch.tensor([goals]))[0, -1]
        probs = logits.softmax(dim=0).tolist()
        choice = ids[int(logits.argmax())]
        self.actions.append(ids.index(choice if simulate_action else row["selected"]))
        return dict(schema="ai-rm/dt-shadow/v1", mode="shadow", request_id=row["request_id"],
                    native=row["selected"], recommendation=choice, policy=dict(zip(ids, probs)))


def compare(model, incumbent, rows, gain):
    """Paired one-step replay on uniform randomized logs. No long-run policy value claim."""
    challenger = Replay(model)
    previous = Replay(incumbent) if incumbent else None
    matches = misses = 0
    diffs, base_diffs = [], []
    for row in ordered(rows):
        check(row["source"] == "probe" and row["propensity"] == 0.5, "DT gate needs uniform probe data")
        check(row["at_ms"] > model["trained_until_ms"], "overlapping DT evaluation")
        base = row["selected"]
        chosen = challenger.step(row)["recommendation"]
        old = previous.step(row)["recommendation"] if previous else None
        hit = chosen == base
        miss = target(row)
        matches += hit
        misses += hit * miss
        # Center reward at 0.5. Inverse propensity is 2 for the sampled action.
        reward = 0.5 - miss
        base_diffs.append((2 * hit - 1) * reward)
        if old is not None:
            diffs.append(2 * (int(hit) - int(old == base)) * reward)

    def summary(values):
        # Block by episode. This is a screening heuristic, not an independence guarantee.
        blocks = [sum(values[i:i + HORIZON]) / HORIZON
                  for i in range(0, len(values) - HORIZON + 1, HORIZON)]
        check(len(blocks) >= 4, "need at least four holdout episodes")
        n = len(blocks)
        mean = sum(blocks) / n
        se = math.sqrt(sum((b - mean) ** 2 for b in blocks) / (n * (n - 1)))
        return dict(gain=mean, lower_screen=mean - 2 * se)

    random_ref = summary(base_diffs)
    prior_ref = summary(diffs) if diffs else None
    passed = (len(rows) // 4 <= matches <= 3 * len(rows) // 4 and random_ref["lower_screen"] > gain
              and (prior_ref is None or prior_ref["lower_screen"] > gain))
    return passed, dict(requests=len(rows), matched=matches, matched_misses=misses,
                        vs_random=random_ref, vs_previous=prior_ref)


def main():
    import argparse
    import json
    from pathlib import Path
    from .__main__ import rows

    parser = argparse.ArgumentParser(description="Replay a two-replica DT checkpoint on a later trace")
    parser.add_argument("trace", type=Path)
    parser.add_argument("checkpoint", type=Path)
    args = parser.parse_args()
    model = json.loads(args.checkpoint.read_text(encoding="utf-8"))
    replay = Replay(model)
    for row in ordered(rows(args.trace)):
        check(row["at_ms"] > model["trained_until_ms"], "overlapping training period")
        print(json.dumps(replay.step(row)))


if __name__ == "__main__":
    main()
