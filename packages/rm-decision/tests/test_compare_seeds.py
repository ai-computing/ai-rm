import json

import pytest

pytest.importorskip("torch")
from examples.compare_seeds import compare, paired
from examples.pretrain import simulate
from rm_decision.transformer import fit


@pytest.mark.parametrize("seeds,steps", [([1], 8), ([1, 1], 8), ([76, 80], 8), ([77, 80], 8),
                                        ([2, 3], 0), ([2, 3], 9)])
def test_invalid_trial(seeds, steps):
    with pytest.raises(ValueError):
        compare(b"{}", seeds, steps)


def test_direction():
    runs = [{"decision_transformer": {"misses": x}, "queue": {"misses": 2}} for x in (0, 2, 3)]
    assert paired(runs, "queue", "misses") == dict(mean_delta=-1 / 3, wins=1, ties=1, losses=1)


def test_paired_replay():
    model = fit(list(simulate(64, 76)), epochs=1)
    raw = json.dumps(model).encode()
    result = compare(raw, [80, 81], 16)
    assert compare(raw, [80, 81], 16) == result
    assert [r["seed"] for r in result["trials"]] == [80, 81]
    for label, summary in result["dt_minus_baseline"].items():
        for metric, pair in summary.items():
            assert pair["wins"] + pair["ties"] + pair["losses"] == 2
            means = result["mean_per_seed"]
            assert pair["mean_delta"] == means["decision_transformer"][metric] - means[label][metric]
