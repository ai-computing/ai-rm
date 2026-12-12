import argparse
import json
from pathlib import Path

import pytest

from rm_decision import evaluate, shadow, train, collect
from rm_decision.model import validate
from examples.generate import traces

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def model():
    return json.loads((ROOT / "rm_decision/demo.json").read_text())


@pytest.fixture
def row():
    return next(traces(2000, 1, 10))


def test_reproducible(model):
    fit = train(traces(1, 1024, 74))
    assert fit["weights"] == pytest.approx(model["weights"])
    report = evaluate(fit, traces(1025, 256, 75))
    assert report["scored"] == 256 and report["logged_brier"] < report["constant_brier"]
    assert "randomized_replay" not in report


def test_mlp(model, row):
    model = json.loads((ROOT / "rm_decision/demo-mlp.json").read_text())
    assert evaluate(model, traces(1025, 256, 75))["logged_brier"] < 0.10
    model["hidden"][0].pop()
    assert shadow(model, row)["reason"] == "abstain"


def test_shadow_never_reads_outcome(model, row):
    result = shadow(model, row)
    row.pop("outcome")
    assert result == shadow(model, row)
    assert result["recommendation"] in ("a", "b")
    assert "outcome" not in result


def test_native_constraints(model, row):
    next(c for c in row["candidates"] if c["id"] != row["selected"])["eligible"] = False
    assert list(shadow(model, row)["risk"]) == [row["selected"]]


def test_ties_retain_native(model, row):
    model["weights"] = [0] * 6
    row["selected"] = "b"
    assert shadow(model, row)["recommendation"] == "b"


@pytest.mark.parametrize("key,value", [("eligible", 1), ("sample_ms", 0), ("sample_ms", 20000001),
                                       ("id", "b"), ("kv_fraction", -0.1), ("queue", True),
                                       ("running", 1.2), ("prefix_tokens", 99999),
                                       ("prefill_tokens_s", float("nan"))])
def test_bad_candidate_abstains(model, row, key, value):
    row["candidates"][0][key] = value
    assert shadow(model, row)["recommendation"] is None


@pytest.mark.parametrize("key", ["role", "source", "model", "pool", "schema", "selected"])
def test_scope(model, row, key):
    row[key] = "different"
    assert shadow(model, row)["reason"] == "abstain"


def test_validation(model, row):
    model["weights"][0] = float("inf")
    with pytest.raises(ValueError):
        validate(model)
    assert shadow(model, row)["reason"] == "abstain"


def test_evaluation(model, row):
    with pytest.raises(ValueError, match="overlapping"):
        evaluate(model, traces(1, 10, 75))
    with pytest.raises(ValueError, match="duplicate"):
        evaluate(model, [row, row])
    row["outcome"]["endpoint"] = "different"
    with pytest.raises(ValueError, match="unselected"):
        evaluate(model, [row])


def test_probe_comparison_ignores_native_margin(model, row):
    row["source"] = model["scope"]["source"] = "probe"
    row["propensity"] = 0.5
    row["outcome"]["endpoint"] = row["selected"] = "b"
    model["weights"] = [0] * 6
    report = evaluate(model, [row])
    assert report["randomized_replay"]["top_choice_matches"] == 0
    assert report["randomized_replay"]["matched_miss_rate"] is None
    row["propensity"] = 1
    with pytest.raises(ValueError):
        evaluate(model, [row])


def test_reject_single_class():
    rows = list(traces(1, 32, 74))
    for row in rows:
        row["outcome"]["status"] = "error"
    with pytest.raises(ValueError, match="both"):
        train(rows)


def test_probe_output(monkeypatch, tmp_path):
    def fake(port, path, body=None):
        if path == "/metrics":
            return ('vllm:num_requests_waiting{model_name="local"} 0.0\n'
                    'vllm:num_requests_running 1\nvllm:kv_cache_usage_perc 0.3')
        if path == "/tokenize":
            return json.dumps({"tokens": [1] * 2048})
        return collect.time.perf_counter()

    monkeypatch.setattr(collect, "request", fake)
    args = argparse.Namespace(ports=[8000, 8001], model="model", pool="pool", count=4, concurrency=2,
                              seed=74, slo=200, speed=5000, output_tokens=8, out=tmp_path / "data.jsonl")
    assert collect.collect(args) == 0
    data = args.out.read_text()
    assert len(data.splitlines()) == 4 and '"prompt"' not in data and '"text"' not in data
    with pytest.raises(ValueError):
        collect.collect(args)


def test_bad_stream_and_missing_gauge():
    with pytest.raises(ValueError):
        collect.first_text([b'data: {"choices":[{"text":"hi"}]}'])
    with pytest.raises(ValueError):
        collect.first_text([b"data: [DONE]"])
    with pytest.raises(ValueError):
        collect.metrics("vllm:num_requests_waiting 1")
