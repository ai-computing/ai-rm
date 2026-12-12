from copy import deepcopy
from contextlib import closing
import json
from unittest.mock import patch

import pytest

torch = pytest.importorskip("torch")
from examples.pretrain import simulate
from rm_decision import learning, loop
from rm_decision import transformer as dt


@pytest.fixture(scope="module")
def checkpoint():
    return dt.fit(list(simulate(64, 1)), epochs=1)


def test_future_and_current_action_mask(checkpoint):
    torch.set_num_threads(1)
    net = dt.load(checkpoint)
    _, states, actions, goals = dt.trajectories(list(simulate(32, 2)))
    original = net(states, actions, goals)
    actions[:, 3:] = 1 - actions[:, 3:]
    states[:, 4:] += 50
    goals[:, 4:] = 0
    assert torch.allclose(net(states, actions, goals)[:, :4], original[:, :4], atol=1e-6)


def test_no_outcome_or_current_action_at_inference(checkpoint):
    a = next(simulate(1, 3))
    b = deepcopy(a)
    del b["outcome"]
    b["selected"] = next(c["id"] for c in b["candidates"] if c["id"] != a["selected"])
    assert dt.Replay(checkpoint).step(a)["policy"] == dt.Replay(checkpoint).step(b)["policy"]


def test_return_to_go():
    rows = list(simulate(32, 4))
    for i, row in enumerate(rows):
        row["outcome"]["ttft_ms"] = 800 if i == 7 else 200
    _, _, _, goals = dt.trajectories(rows)
    assert goals[0].tolist() == [i / 8 for i in range(7, -1, -1)]
    assert goals[1, 0] == 1


def test_replay_refuses_mismatch_or_duplicate(checkpoint):
    rows = list(simulate(2, 5))
    replay = dt.Replay(checkpoint)
    replay.step(rows[0])
    with pytest.raises(ValueError):
        replay.step(rows[0])
    rows[1]["model"] = "other"
    with pytest.raises(ValueError):
        replay.step(rows[1])


def test_fine_tune_and_decline(checkpoint, tmp_path):
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    state = tmp_path / "dt"
    initial = tmp_path / "init.json"
    initial.write_text(json.dumps(checkpoint))
    data = list(simulate(128, 6))
    for i, row in enumerate(data):
        row.update(source="probe", propensity=0.5)
        row["selected"] = row["outcome"]["endpoint"] = f"replica-{i % 2}"
        row["outcome"]["ttft_ms"] = (i % 3) * 300
    (inbox / "sample.jsonl").write_text("".join(json.dumps(r) + "\n" for r in data))
    loop.main(["--inbox", str(inbox), "--state", str(state), "--engine", "dt", "--initial", str(initial),
               "--minimum", "64", "--every", "64", "--holdout", "64", "--gain", "1"])
    candidate = json.loads((state / "candidate.json").read_text())
    assert candidate["fine_tuned"] and candidate["parameters"] != checkpoint["parameters"]
    assert not (state / "shadow.json").exists()
    assert candidate["trained_until_ms"] < data[64]["at_ms"]
    with closing(learning.connect(state)) as db:
        assert learning.get(db, "active") is None


def test_screen_checks_both_policies(checkpoint):
    rows = list(simulate(64, 7))
    for i, row in enumerate(rows):
        row.update(source="probe", propensity=0.5)
        row["at_ms"] += 10000000
        row["outcome"]["at_ms"] += 10000000
        for c in row["candidates"]:
            c["sample_ms"] += 10000000
        row["outcome"]["ttft_ms"] = 100 if i % 2 else 700
    decisions = [{"recommendation": row["selected"] if i % 2 else "other"} for i, row in enumerate(rows)]
    with patch.object(dt.Replay, "step", side_effect=decisions):
        assert dt.compare(checkpoint, None, rows, 0.005)[0]
    with patch.object(dt.Replay, "step", side_effect=[item for d in decisions for item in (d, d)]):
        assert not dt.compare(checkpoint, checkpoint, rows, 0.005)[0]
    rows[0]["propensity"] = 0.99
    with pytest.raises(ValueError):
        dt.compare(checkpoint, None, rows, 0.005)


def test_arena_replays_deterministically(checkpoint):
    from examples.arena import arena
    result = arena(checkpoint, count=16)
    assert result == arena(checkpoint, count=16)
    assert "decision_transformer" in result["results"]
