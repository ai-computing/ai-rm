"""Local event ledger and chronological challenger evaluation. SQLite is authoritative."""
import json
import sqlite3

from .model import MLP, MODEL, candidates, check, evaluate, scope, shadow, target, train, training_set, validate


def connect(root):
    db = sqlite3.connect(root / "ledger.sqlite")
    db.executescript("""
        CREATE TABLE IF NOT EXISTS state (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS requests (
            id TEXT PRIMARY KEY, started INTEGER NOT NULL, finished INTEGER NOT NULL,
            event TEXT NOT NULL, prediction TEXT);
        CREATE INDEX IF NOT EXISTS by_start ON requests(started, id);
        CREATE TABLE IF NOT EXISTS rounds (
            id INTEGER PRIMARY KEY, report TEXT NOT NULL, model TEXT);
        CREATE TABLE IF NOT EXISTS imports (name TEXT PRIMARY KEY, digest TEXT NOT NULL);
    """)
    return db


def get(db, key, default=None):
    row = db.execute("SELECT value FROM state WHERE key=?", (key,)).fetchone()
    return json.loads(row[0]) if row else default


def put(db, key, value):
    db.execute("INSERT OR REPLACE INTO state VALUES (?, ?)", (key, json.dumps(value)))


def weights(db, version):
    if version is None:
        return None
    row = db.execute("SELECT model FROM rounds WHERE id=?", (version,)).fetchone()
    check(row and row[0], "no promoted model for this version")
    model = json.loads(row[0])
    if model["schema"] in (MODEL, MLP):
        validate(model)
    else:
        from .transformer import load
        load(model)
    return model


def export(db, root):
    """Rebuild the atomic read-only consumer snapshot after a commit or restart."""
    candidate = get(db, "last_candidate")
    if candidate:
        tmp = root / ".candidate.tmp"
        tmp.write_text(json.dumps(candidate, allow_nan=False), encoding="utf-8")
        tmp.replace(root / "candidate.json")
    version = get(db, "active")
    if version is not None:
        model = weights(db, version)
        model["shadow_version"] = version
        tmp = root / ".shadow.tmp"
        tmp.write_text(json.dumps(model, indent=2, allow_nan=False) + "\n", encoding="utf-8")
        tmp.replace(root / "shadow.json")


def cleaned(row):
    """Only persist routing fields. Never copy arbitrary input payloads."""
    identity = scope(row)
    eligible = candidates(row)
    target(row)
    keys = ("schema", "request_id", "at_ms", "input_tokens", "ttft_slo_ms", "selected")
    result = dict(identity, **{key: row[key] for key in keys})
    if row["source"] == "probe":
        check(row["propensity"] == 0.5 and len(eligible) == 2, "invalid probe policy")
        result["propensity"] = 0.5
    result["candidates"] = []
    for c in row["candidates"]:
        fields = ["id", "eligible"]
        if c["eligible"]:
            fields.extend(["queue", "running", "sample_ms", "prefix_tokens", "kv_fraction", "prefill_tokens_s"])
        result["candidates"].append({key: c[key] for key in fields})
    outcome = row["outcome"]
    fields = ["endpoint", "status", "at_ms"]
    if outcome["status"] == "ok":
        fields.append("ttft_ms")
    result["outcome"] = {key: outcome[key] for key in fields}
    return result


def ingest(db, rows, limit):
    """Called inside a transaction. Conflicting replays reject the entire batch."""
    version = get(db, "active")
    model = weights(db, version)
    contract = get(db, "contract")
    dt_mode = get(db, "config", {}).get("policy") == "dt"
    replay = None
    if model and model["schema"] == "ai-rm/decision-transformer/v1":
        from .transformer import Replay, ordered
        replay = Replay(model)
        rows = ordered(rows)
    total = db.execute("SELECT count(*) FROM requests").fetchone()[0]
    added = 0
    for raw in rows:
        row = cleaned(raw)
        key = row["request_id"]
        current = dict(scope(row), ttft_slo_ms=row["ttft_slo_ms"])
        if dt_mode:
            check(row["source"] == "probe" and len(row["candidates"]) == 2,
                  "DT requires two uniformly probed replicas")
            current["replicas"] = sorted(c["id"] for c in row["candidates"])
        if contract is None:
            put(db, "contract", current)
            contract = current
        check(contract == current, "changed source, pool, model, role or SLO: use a new state directory")
        body = json.dumps(row, sort_keys=True, allow_nan=False)
        prev = db.execute("SELECT event FROM requests WHERE id=?", (key,)).fetchone()
        if prev:
            check(prev[0] == body, "conflicting request ID")
            continue
        check(total + added < limit, "ledger full: archive it and start another directory")
        prediction = None
        if model and row["at_ms"] > model["trained_until_ms"]:
            decision = replay.step(row) if replay else shadow(model, row)
            prediction = json.dumps(dict(decision, shadow_version=version))
        db.execute("INSERT INTO requests VALUES (?, ?, ?, ?, ?)",
                   (key, row["at_ms"], row["outcome"]["at_ms"], body, prediction))
        added += 1
    return added


def fit(rows, engine):
    if engine == "logit":
        return train(rows)
    import torch
    from .fit import fit as fit_mlp

    torch.set_num_threads(1)
    model = fit_mlp(*training_set(rows), torch.device("cpu"), 1, 0, 60)
    validate(model)
    return model


def balanced(rows, minimum):
    misses = sum(target(r) for r in rows)
    return minimum <= misses <= len(rows) - minimum


def advance(db, args):
    """Reserve a new, strictly later test window for every attempted promotion."""
    mark = get(db, "watermark", -1)
    fresh = db.execute("SELECT count(*) FROM requests WHERE started > ?", (mark,)).fetchone()[0]
    if fresh < args.every:
        return {"action": "waiting_fresh", "fresh": fresh}
    test = [json.loads(r[0]) for r in db.execute(
        "SELECT event FROM requests WHERE started > ? ORDER BY started DESC, id LIMIT ?", (mark, args.holdout))]
    boundary = test[-1]["at_ms"]
    training = [json.loads(r[0]) for r in db.execute(
        "SELECT event FROM requests WHERE finished < ? ORDER BY started DESC, id LIMIT ?", (boundary, args.window))]
    info = dict(train=len(training), holdout=len(test), test_start_ms=boundary, test_end_ms=test[0]["at_ms"])
    if len(training) < args.minimum:
        return dict(info, action="waiting_train")
    if not balanced(training, args.per_class) or not balanced(test, args.per_class):
        return dict(info, action="waiting_classes")
    if any(r["outcome"]["status"] == "error" for r in test):
        return dict(info, action="holdout_errors")

    incumbent = weights(db, get(db, "active"))
    if args.engine == "dt":
        from . import transformer
        initial = incumbent
        if initial is None and args.initial:
            initial = args.seed_model
        candidate = transformer.fit(training, initial)
        promote, metrics = transformer.compare(candidate, incumbent, test, args.gain)
        previous = None
    else:
        candidate = fit(training, args.engine)
        metrics = evaluate(candidate, test)
        previous = evaluate(incumbent, test)["logged_brier"] if incumbent else None
        baseline = metrics["constant_brier"]
        threshold = min(baseline, previous) if incumbent else baseline
        promote = metrics["logged_brier"] + args.gain < threshold
    report = dict(info, action="promoted" if promote else "retained", engine=args.engine,
                  previous_version=get(db, "active"), previous_brier=previous, gain_required=args.gain,
                  evaluation=metrics)
    with db:
        version = db.execute("INSERT INTO rounds(report, model) VALUES (?, ?)",
                             (json.dumps(report), json.dumps(candidate) if promote else None)).lastrowid
        if args.engine == "dt":
            put(db, "last_candidate", candidate)
        if promote:
            put(db, "active", version)
        put(db, "watermark", test[0]["at_ms"])
    return dict(report, round=version)
