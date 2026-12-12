import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import integration_report as ir


def rows(run):
    tags = dict(model="sim-model", workload="pd-smoke", kv_transport="shm", run_id=run)
    return [dict(name=k, value=1, tags=tags) for k in ir.METRICS]


def test_pair():
    left, right = rows("a"), rows("b")
    left[0]["value"] = 0
    data = ir.report(left, right)
    assert data["metrics"]["tok_s"]["delta"] == 1
    assert "SIMULATION" in ir.html(data)


@pytest.mark.parametrize("case", ["model", "workload", "kv_transport", "run_id", "missing", "duplicate",
                                  "nan", "incomplete", "mixed", "bool"])
def test_invalid(case):
    b = rows("b")
    if case in ir.KEYS:
        b[0]["tags"][case] = "a"
    elif case == "missing":
        b.pop()
    elif case == "duplicate":
        b.append(b[0])
    elif case == "mixed":
        b[0]["tags"] = dict(b[0]["tags"], run_id="other")
    elif case == "incomplete":
        b = []
    else:
        b[0]["value"] = True if case == "bool" else float("nan")
    with pytest.raises(ValueError):
        ir.report(rows("a"), b)


def test_snapshots_escape_and_omit_payloads():
    loc = dict(schema="ai-rm/locality/v1", action="reuse", pool="a", model="<script>", target="pin",
               nodes={"x": "cool"}, suggested_node="x", baseline_node="x", reservation_draft="private")
    start = dict(action="patched", node="x", units=1, watts=10, millicents_hour=10, patch="private")
    output = ir.html(ir.report(locality=loc, start=start))
    assert "&lt;script&gt;" in output and "<script>" not in output and "private" not in output
