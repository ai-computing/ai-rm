"""Collect and retrain locally. Only the offline shadow model can change."""
import argparse
from contextlib import closing
import fcntl
import hashlib
import http.client
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import time

from . import collect
from .__main__ import rows
from .learning import advance, connect, export, get, ingest, put, weights
from .model import check, number


def import_files(db, folder, limit):
    check(folder.is_dir(), "inbox directory missing")
    count = 0
    for path in sorted(folder.glob("*.jsonl")):
        check(path.is_file() and not path.is_symlink(), "expected regular input file")
        known = db.execute("SELECT digest FROM imports WHERE name=?", (path.name,)).fetchone()
        if known:
            continue  # completed shards are immutable and named uniquely
        check(path.stat().st_size <= 64 * 1024 * 1024, "split files into <=64 MiB shards")
        raw = path.read_bytes()
        events = (json.loads(line) for line in raw.splitlines())
        with db:
            count += ingest(db, events, limit)
            db.execute("INSERT INTO imports VALUES (?, ?)", (path.name, hashlib.sha256(raw).hexdigest()))
    return count


def collect_batch(db, args):
    index = get(db, "batch", 0)
    level = args.levels[index % len(args.levels)]
    count = db.execute("SELECT count(*) FROM requests").fetchone()[0]
    check(count + args.batch_size <= args.limit, "insufficient remaining capacity for another batch")
    with tempfile.TemporaryDirectory(dir=args.state) as folder:
        settings = argparse.Namespace(ports=args.ports, model=args.model, pool=args.pool, speed=args.speed,
                                      slo=args.slo, count=args.batch_size, concurrency=level, seed=74 + index,
                                      output_tokens=args.output_tokens, out=Path(folder) / "batch.jsonl")
        check(collect.collect(settings) == 0, "probe errors: discarded batch")
        with db:
            added = ingest(db, rows(settings.out), args.limit)
            put(db, "batch", index + 1)
        return added


def configure(db, args):
    # Never send traffic after an accidental configuration change on restart.
    config = {"mode": "inbox" if args.inbox else "probe"}
    if args.engine == "dt":
        config["policy"] = "dt"
        if args.initial:
            content = args.initial.read_bytes()
            config["initial_sha256"] = hashlib.sha256(content).hexdigest()
            args.seed_model = json.loads(content)
            check(args.seed_model["scope"]["source"] == "synthetic", "expected synthetic initialization")
            from .transformer import load
            load(args.seed_model)
    if args.probe:
        config.update({k: getattr(args, k) for k in ("model", "pool", "ports", "speed", "slo", "output_tokens")})
    else:
        config["path"] = str(args.inbox.resolve())
    check(get(db, "config", config) == config, "source changed: choose another state directory")
    with db:
        put(db, "config", config)


def run(db, args):
    if args.status:
        report = db.execute("SELECT id, report FROM rounds ORDER BY id DESC LIMIT 1").fetchone()
        counts = db.execute("SELECT count(*),count(prediction) FROM requests").fetchone()
        print(json.dumps(dict(active=get(db, "active"), requests=counts[0], predictions=counts[1],
                              contract=get(db, "contract"),
                              latest=dict(json.loads(report[1]), round=report[0]) if report else None)))
        return
    if args.restore is not None:
        weights(db, args.restore)
        with db:
            put(db, "active", args.restore)
        export(db, args.state)
        print(json.dumps({"action": "restored", "active": args.restore}))
        return
    configure(db, args)
    export(db, args.state)
    failures = 0
    iteration = 0
    while not args.cycles or iteration < args.cycles:
        iteration += 1
        try:
            added = import_files(db, args.inbox, args.limit) if args.inbox else collect_batch(db, args)
        except (OSError, http.client.HTTPException, ValueError, TypeError, KeyError) as exc:
            failures += 1
            if args.inbox or failures >= 3 or iteration == args.cycles:
                raise
            print(json.dumps({"action": "retry", "attempt": failures, "error": type(exc).__name__}), flush=True)
        else:
            failures = 0
            report = advance(db, args)
            export(db, args.state)
            print(json.dumps(dict(report, added=added, active=get(db, "active"))), flush=True)
        if not args.cycles or iteration < args.cycles:
            time.sleep(args.interval * 2**failures)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--state", type=Path, required=True)
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--probe", action="store_true", help="send real traffic to two dedicated local vLLM replicas")
    mode.add_argument("--inbox", type=Path, help="immutable, completed JSONL shards")
    mode.add_argument("--status", action="store_true", help="inspect the local ledger, including during collection")
    mode.add_argument("--restore", type=int, help="restore a previously promoted shadow version and exit")
    p.add_argument("--cycles", type=int, default=1, help="0 repeats until interrupted or storage limit")
    p.add_argument("--interval", type=int, default=300)
    p.add_argument("--limit", type=int, default=100000)
    p.add_argument("--engine", choices=["logit", "mlp", "dt"], default="logit")
    p.add_argument("--initial", type=Path, help="synthetic DT initialization checkpoint")
    p.add_argument("--minimum", type=int, default=512)
    p.add_argument("--window", type=int, default=4096)
    p.add_argument("--holdout", type=int, default=128)
    p.add_argument("--every", type=int, default=512)
    p.add_argument("--per-class", type=int, default=8)
    p.add_argument("--gain", type=float, default=0.005)
    p.add_argument("--model")
    p.add_argument("--pool")
    p.add_argument("--slo", type=float)
    p.add_argument("--speed", type=float)
    p.add_argument("--ports", type=int, nargs=2, default=[8000, 8001])
    p.add_argument("--batch-size", type=int, default=128)
    p.add_argument("--levels", nargs="+", type=int, default=[1, 4, 12])
    p.add_argument("--output-tokens", type=int, default=32)
    args = p.parse_args(argv)
    try:
        check(args.cycles >= 0 and args.interval >= 1, "invalid repeat settings")
        check(32 <= args.minimum <= args.window and 2 <= args.holdout <= args.every
              and 2 * args.per_class <= min(args.minimum, args.holdout) and args.per_class >= 1
              and args.limit >= max(args.minimum + args.holdout, args.every), "invalid window or sample counts")
        number(args.gain, 0, 1)
        if args.probe:
            check(args.model and args.pool and args.slo and args.speed, "probe requires model, pool, slo, speed")
            check(all(1 <= n <= 64 for n in args.levels), "invalid concurrency")
        if args.initial:
            check(args.engine == "dt" and args.initial.is_file(), "expected an existing DT initialization file")
        if args.engine == "dt":
            check(args.holdout >= 32 and args.holdout % 8 == 0, "DT holdout must contain whole 8-step episodes")
        if args.engine in ("mlp", "dt"):
            import torch  # fail before collecting if the optional dependency is absent
        if args.status or args.restore is not None:
            check((args.state / "ledger.sqlite").is_file(), "state does not exist")
        if args.status:
            with closing(sqlite3.connect((args.state / "ledger.sqlite").resolve().as_uri() + "?mode=ro", uri=True)) as db:
                run(db, args)
            return
        previous = os.umask(0o077)
        try:
            locked(args)
        finally:
            os.umask(previous)
    except (ValueError, TypeError, OSError, KeyError, sqlite3.Error, http.client.HTTPException, ImportError) as exc:
        p.error(str(exc))


def locked(args):
    args.state.mkdir(parents=True, exist_ok=True)
    with (args.state / "worker.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with closing(connect(args.state)) as db:
            run(db, args)


if __name__ == "__main__":
    main()
