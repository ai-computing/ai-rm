"""Logistic deadline-risk model. Train only on the endpoint actually selected."""
import hashlib
import json
import math

TRACE = "ai-rm/routing/v1"
MLP = "ai-rm/ttft-mlp/v1"
MODEL = "ai-rm/ttft-logit/v1"
FEATURES = ("bias", "queue_log", "running_log", "kv_fraction", "prefill_budget_log", "prefix_fraction")
MAX_AGE_MS = 2000


def check(condition, reason):
    if not condition:
        raise ValueError(reason)


def number(value, lo, hi, integer=False):
    check(type(value) in ((int,) if integer else (int, float)) and lo <= value <= hi, "invalid numeric input")
    return value


def text(value):
    check(isinstance(value, str) and 0 < len(value.strip()) <= 256, "invalid identifier")
    return value


def scope(row):
    check(row["schema"] == TRACE and row["source"] in ("synthetic", "observed", "probe"), "unsupported trace")
    check(row["role"] in ("serve", "decode"), "unknown role")
    return {k: text(row[k]) for k in ("source", "pool", "model", "role")}


def features(row, candidate):
    tokens = number(row["input_tokens"], 1, 10**7, True)
    budget = number(row["ttft_slo_ms"], 1, 10**7)
    queue = number(candidate["queue"], 0, 10**7, True)
    running = number(candidate["running"], 0, 10**7, True)
    kv = number(candidate["kv_fraction"], 0, 1)
    hit = number(candidate["prefix_tokens"], 0, tokens, True)
    speed = number(candidate["prefill_tokens_s"], 0.001, 10**10)
    work = (tokens - hit) * 1000 / (speed * budget)
    return (1.0, math.log1p(queue), math.log1p(running), kv, math.log1p(work), hit / tokens)


def candidates(row):
    text(row["request_id"])
    now = number(row["at_ms"], 0, 2**53, True)
    items = row["candidates"]
    check(isinstance(items, list) and 1 <= len(items) <= 4096, "invalid candidate set")
    seen, eligible = set(), {}
    for item in items:
        key = text(item["id"])
        check(key not in seen, "duplicate endpoint")
        seen.add(key)
        check(type(item["eligible"]) is bool, "invalid eligibility")
        if not item["eligible"]:
            continue
        stamp = number(item["sample_ms"], 0, now, True)
        check(now - stamp <= MAX_AGE_MS, "stale telemetry")
        eligible[key] = features(row, item)
    check(text(row["selected"]) in eligible, "native selection not eligible")
    return eligible


def target(row):
    outcome = row["outcome"]
    check(outcome["endpoint"] == row["selected"], "outcome for unselected endpoint")
    number(outcome["at_ms"], row["at_ms"], 2**53, True)
    if outcome["status"] == "error":
        return 1
    check(outcome["status"] == "ok", "unknown outcome")
    return int(number(outcome["ttft_ms"], 0, 10**9) > row["ttft_slo_ms"])


def risk(weights, x):
    z = sum(w * v for w, v in zip(weights, x))
    return 1 / (1 + math.exp(-max(-40, min(40, z))))


def validate(model):
    check(model["schema"] in (MODEL, MLP) and model["features"] == list(FEATURES), "incompatible model")
    width = len(FEATURES)
    if model["schema"] == MLP:
        hidden = model["hidden"]
        check(isinstance(hidden, list) and 1 <= len(hidden) <= 128, "wrong hidden layer")
        for unit in hidden:
            check(isinstance(unit, list) and len(unit) == width, "wrong input size")
            for w in unit:
                number(w, -100, 100)
        width = len(hidden) + 1
    check(isinstance(model["weights"], list) and len(model["weights"]) == width, "wrong weights")
    for w in model["weights"]:
        number(w, -100, 100)
    number(model["prior"], 0, 1)
    number(model["trained_until_ms"], 0, 2**53, True)


def training_set(rows):
    data, seen = [], set()
    cutoff = 0
    digest = hashlib.sha256()
    for row in rows:
        current = scope(row)
        if not data:
            training_scope = current
        check(training_scope == current, "mixed scopes")
        x = candidates(row)[row["selected"]]
        y = target(row)
        check(row["request_id"] not in seen, "duplicate request")
        seen.add(row["request_id"])
        cutoff = max(cutoff, row["outcome"]["at_ms"])
        data.append((x, y))
        digest.update(json.dumps([x, y], separators=(",", ":")).encode())
    check(len(data) >= 32, "need at least 32 observations")
    prior = sum(y for _, y in data) / len(data)
    check(0 < prior < 1, "need both successes and misses")
    return data, dict(scope=training_scope, observations=len(data), prior=prior,
                      trained_until_ms=cutoff, xy_sha256=digest.hexdigest())


def train(rows):
    data, metadata = training_set(rows)
    prior = metadata["prior"]
    # Deterministic batch gradient descent with L2 on slopes only.
    weights = [math.log(prior / (1 - prior))] + [0.0] * (len(FEATURES) - 1)
    rate = 3 / max(sum(v * v for v in x) for x, _ in data)
    for _ in range(240):
        grad = [0.0] * len(weights)
        for x, y in data:
            error = risk(weights, x) - y
            for i, v in enumerate(x):
                grad[i] += error * v
        weights = [w - rate * (g / len(data) + (0.002 * w if i else 0))
                   for i, (w, g) in enumerate(zip(weights, grad))]
    model = dict(schema=MODEL, features=list(FEATURES), weights=weights, **metadata)
    validate(model)
    return model


def predict(model, x):
    if model["schema"] == MLP:
        x = [1.0] + [max(0.0, sum(w * v for w, v in zip(unit, x))) for unit in model["hidden"]]
    return risk(model["weights"], x)


def shadow(model, row, margin=0.05):
    """Compare with the native decision without reading the observed outcome."""
    result = {"schema": "ai-rm/shadow/v1", "mode": "shadow", "recommendation": None}
    try:
        validate(model)
        number(margin, 0, 1)
        check(scope(row) == model["scope"], "scope mismatch")
        xs = candidates(row)
        selected = row["selected"]
        scores = {k: predict(model, x) for k, x in xs.items()}
        best = min(scores, key=lambda k: (scores[k], k))
        gain = scores[selected] - scores[best]
        pick = best if gain > margin else selected
        result.update(request_id=row["request_id"], native=selected, recommendation=pick,
                      risk=scores, reason="lower_risk" if pick != selected else "retain_native")
    except (KeyError, TypeError, ValueError, AttributeError):
        result["reason"] = "abstain"
    return result


def evaluate(model, rows):
    """Predictive quality on logged actions only, never impute alternative outcomes."""
    validate(model)
    seen = set()
    errors, reference = [], []
    changes = misses = matches = matched_misses = 0
    for row in rows:
        check(scope(row) == model["scope"], "scope mismatch")
        check(number(row["at_ms"], 0, 2**53, True) > model["trained_until_ms"], "overlapping time ranges")
        key = text(row["request_id"])
        check(key not in seen, "duplicate request")
        seen.add(key)
        decision = shadow(model, row)
        if decision["recommendation"] is None:
            continue
        y = target(row)
        errors.append((decision["risk"][row["selected"]] - y) ** 2)
        reference.append((model["prior"] - y) ** 2)
        changes += decision["recommendation"] != row["selected"]
        misses += y
        if row["source"] == "probe":
            check(row["propensity"] == 0.5 and len(decision["risk"]) == 2, "unexpected probe policy")
            # Do not let the model see the randomized choice in this comparison.
            # The margin-based shadow recommendation depends on that choice.
            top = min(decision["risk"], key=lambda k: (decision["risk"][k], k))
            if top == row["selected"]:
                matches += 1
                matched_misses += y
    n = len(errors)
    check(n, "no scorable observations")
    result = dict(schema="ai-rm/evaluation/v1", scope=model["scope"], requests=len(seen),
                scored=n, abstained=len(seen) - n, disagreements=changes, native_misses_scored=misses,
                  logged_brier=sum(errors) / n, constant_brier=sum(reference) / n)
    if model["scope"]["source"] == "probe":
        result["randomized_replay"] = dict(top_choice_matches=matches, misses_on_matches=matched_misses,
                                           random_miss_rate=misses / n,
                                           matched_miss_rate=matched_misses / matches if matches else None)
    return result
