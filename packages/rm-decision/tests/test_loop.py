import argparse
import fcntl
import json
from contextlib import closing

import pytest

from examples.generate import traces
from rm_decision import learning, loop


@pytest.fixture
def db(tmp_path):
    with closing(learning.connect(tmp_path)) as conn:
        yield conn


def settings(**kwargs):
    options = dict(every=128, holdout=64, window=512, minimum=128, per_class=2, gain=0.005, engine="logit")
    return argparse.Namespace(**dict(options, **kwargs))


def insert(db, data):
    with db:
        return learning.ingest(db, data, 10000)


def test_fresh_evaluation_and_restore(db, tmp_path, capsys):
    insert(db, traces(1, 256, 74))
    first = learning.advance(db, settings())
    assert first["action"] == "promoted"
    original = learning.weights(db, 1)
    assert original["trained_until_ms"] < first["test_start_ms"]
    assert learning.advance(db, settings())["action"] == "waiting_fresh"
    insert(db, traces(257, 128, 75))
    second = learning.advance(db, settings(gain=1))
    assert second["action"] == "retained" and second["previous_version"] == 1
    assert second["test_start_ms"] > first["test_end_ms"]
    assert learning.get(db, "active") == 1
    loop.main(["--state", str(tmp_path), "--status"])
    status = json.loads(capsys.readouterr().out)
    assert status["predictions"] == 128 and status["requests"] == 384
    loop.main(["--state", str(tmp_path), "--restore", "1"])
    assert json.loads((tmp_path / "shadow.json").read_text())["weights"] == original["weights"]
    with pytest.raises(SystemExit):
        loop.main(["--state", str(tmp_path), "--restore", "2"])


def test_no_future_leakage(db):
    batch = list(traces(1, 256, 74))
    batch[10]["outcome"]["at_ms"] = batch[-1]["at_ms"]
    insert(db, batch)
    report = learning.advance(db, settings())
    assert report["train"] == 191 and report["holdout"] == 64


def test_dedup_and_payload_minimization(db):
    row = next(traces(1, 1, 74))
    row["prompt"] = row["outcome"]["body"] = row["candidates"][0]["private"] = "SECRET"
    assert insert(db, [row, row]) == 1
    assert "SECRET" not in db.execute("SELECT event FROM requests").fetchone()[0]
    row["input_tokens"] += 1
    with pytest.raises(ValueError, match="conflicting"):
        insert(db, [next(traces(2, 1, 74)), row])
    assert db.execute("SELECT count(*) FROM requests").fetchone()[0] == 1


@pytest.mark.parametrize("field,value", [("ttft_slo_ms", 1), ("source", "observed"), ("pool", "other"),
                                         ("model", "another"), ("role", "decode")])
def test_separate_contracts(db, field, value):
    a, b = traces(1, 2, 74)
    insert(db, [a])
    b[field] = value
    with pytest.raises(ValueError, match="changed"):
        insert(db, [b])


def test_insufficient_classes_and_errors(db):
    batch = list(traces(1, 256, 74))
    for row in batch[-64:]:
        row["outcome"]["ttft_ms"] = 2
    insert(db, batch)
    assert learning.advance(db, settings())["action"] == "waiting_classes"
    more = list(traces(257, 128, 75))
    more[-1]["outcome"]["status"] = "error"
    insert(db, more)
    assert learning.advance(db, settings())["action"] == "holdout_errors"
    assert learning.get(db, "active") is None


def test_durable_inbox_restart(tmp_path, capsys):
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    state = tmp_path / "state"
    args = ["--state", str(state), "--inbox", str(inbox)]
    (inbox / "part.tmp").write_text("uncommitted")
    payload = "".join(json.dumps(row) + "\n" for row in traces(1, 720, 74))
    (inbox / "1.jsonl").write_text(payload)
    loop.main(args)
    assert json.loads(capsys.readouterr().out)["added"] == 720
    model = state / "shadow.json"
    before = model.read_bytes()
    model.write_text("interrupted copy")
    (inbox / "2.jsonl").write_text(payload)
    loop.main(args)
    assert json.loads(capsys.readouterr().out)["added"] == 0
    assert model.read_bytes() == before
    with (state / "worker.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        with pytest.raises(SystemExit):
            loop.main(args)


def test_limit_rolls_back(db):
    with pytest.raises(ValueError, match="full"), db:
        learning.ingest(db, traces(1, 3, 74), 2)
    assert db.execute("SELECT count(*) FROM requests").fetchone()[0] == 0


def test_probe_retries_and_stops(tmp_path, monkeypatch):
    delays = []
    monkeypatch.setattr(loop.time, "sleep", delays.append)
    monkeypatch.setattr(loop.collect, "collect", lambda _: 1)
    with pytest.raises(SystemExit):
        loop.main(["--probe", "--state", str(tmp_path), "--cycles", "0", "--interval", "5",
                   "--pool", "p", "--model", "m", "--slo", "100", "--speed", "5000"])
    assert delays == [10, 20]
    assert not (tmp_path / "shadow.json").exists()


def test_probe_iterations_restart_and_lock_configuration(tmp_path, monkeypatch):
    levels = []

    def fake(args):
        levels.append(args.concurrency)
        with args.out.open("x") as f:
            for row in traces(128 * (args.seed - 74) + 1, 128, args.seed):
                row.update(source="probe", propensity=0.5)
                print(json.dumps(row), file=f)
        return 0

    monkeypatch.setattr(loop.collect, "collect", fake)
    monkeypatch.setattr(loop.time, "sleep", lambda _: None)
    args = ["--probe", "--state", str(tmp_path), "--pool", "demo", "--model", "sim-model",
            "--slo", "400", "--speed", "5000"]
    loop.main(args + ["--cycles", "3"])
    loop.main(args + ["--cycles", "2"])
    assert levels == [1, 4, 12, 1, 4]
    assert (tmp_path / "shadow.json").exists()
    with pytest.raises(SystemExit):
        loop.main(args + ["--slo", "500"])
    assert len(levels) == 5
