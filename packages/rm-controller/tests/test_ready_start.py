import json
from pathlib import Path
from unittest.mock import Mock

import pytest

from rm_controller import controller, ready_start as start
from test_locality import bundle, TARGET, RESOURCE

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


@pytest.fixture
def inputs():
    policy = json.loads((EXAMPLES / "start.json").read_text())
    data = bundle()
    data["snapshot"]["onggi"]["resource"] = RESOURCE
    for row in data["nodes"]["items"]:
        row["metadata"]["labels"] = {start.apply.HOSTNAME: row["metadata"]["name"]}
    annotations = {start.PREFIX + "start-" + k: policy[k] for k in ("pool", "model", "target", "accelerator")}
    resources = {k: {RESOURCE: "2"} for k in ("requests", "limits")}
    dep = {"metadata": {"name": "chat", "namespace": "team-a", "resourceVersion": "19",
                        "annotations": annotations},
           "spec": {"replicas": 0, "template": {"spec": {"containers": [{"resources": resources}]}}}}
    obj = start.locality._draft(TARGET, "b", 100)
    obj["metadata"] = {"name": policy["reservation"], "generation": 2}
    variant, build = TARGET.split("/")
    obj["status"] = {"phase": "Ready", "observedGeneration": 2,
                     "nodes": [{"node": "b", "variantID": variant, "buildID": build, "state": "Ready"}]}
    return controller.load_spec(EXAMPLES / "start.yaml"), data, policy, dep, obj


def attempt(inputs, execute=True):
    spec, data, policy, dep, obj = inputs
    run = Mock(side_effect=[dep, obj, None])
    result = start.reconcile(spec, data, policy, run, now=101, execute=execute)
    return result, run.call_args_list


def test_gate(inputs):
    preview, calls = attempt(inputs, False)
    assert preview["action"] == "would_patch" and len(calls) == 2
    result, calls = attempt(inputs)
    assert result["action"] == "patched" and calls[-1].args[0] == "patch"
    patch = json.loads(calls[-1].args[-1])
    assert patch["metadata"]["resourceVersion"] == "19"
    assert patch["spec"] == {"replicas": 1, "template": {"spec": {"nodeSelector": {start.apply.HOSTNAME: "b"}}}}


def test_create_then_wait(inputs):
    inputs[1]["snapshot"]["onggi"]["nodes"]["b"] = "not_reported"
    result, calls = attempt((*inputs[:-1], None))
    assert result["node"] == "a" and result["action"] == "created"
    assert json.loads(calls[-1].kwargs["stdin"])["spec"]["nodes"] == ["a"]
    result, calls = attempt(inputs)
    assert result["node"] == "b" and result["action"] == "waiting" and len(calls) == 2


@pytest.mark.parametrize("field,value", [("observedGeneration", 1), ("phase", "Fetching"), ("nodes", [])])
def test_not_ready(inputs, field, value):
    inputs[-1]["status"][field] = value
    result, calls = attempt(inputs)
    assert result["action"] == "waiting" and len(calls) == 2


@pytest.mark.parametrize("case", ["context", "model", "target", "resource", "max_units", "max_watts",
                                  "max_millicents_hour", "namespace", "accelerator", "pool"])
def test_policy(inputs, case):
    inputs[2][case] = 1 if case.startswith("max_") else "other"
    with pytest.raises(ValueError):
        attempt(inputs)


@pytest.mark.parametrize("case", ["expired", "pin", "stale", "disabled", "managed", "live", "size", "selector",
                                  "hostname", "missing", "pressure", "full", "unavailable"])
def test_refuse(inputs, case):
    _, data, policy, dep, obj = inputs
    pod = dep["spec"]["template"]["spec"]
    if case == "expired":
        obj["spec"]["end"] = "1970-01-01T00:02:00Z"
    elif case == "pin":
        obj["spec"]["buildID"] = "b-aaaaaaaaaaaa"
    elif case == "stale":
        data["snapshot"]["source_states"]["onggi"] = "stale"
    elif case == "disabled":
        dep["metadata"]["annotations"][start.PREFIX + "start-model"] = "other"
    elif case == "managed":
        dep["metadata"]["annotations"][start.apply.POOL_ANNOTATION] = "chat"
    elif case == "live":
        dep["spec"]["replicas"] = 1
    elif case == "size":
        pod["containers"][0]["resources"]["limits"][RESOURCE] = "1"
    elif case == "selector":
        pod["nodeSelector"] = {start.apply.HOSTNAME: "a"}
    elif case == "hostname":
        data["nodes"]["items"][0]["metadata"]["labels"][start.apply.HOSTNAME] = "b"
    elif case == "missing":
        del policy["nodes"]["b"]
    elif case == "pressure":
        data["snapshot"]["onggi"]["nodes"]["b"] = "hot"
    elif case == "full":
        data["snapshot"]["resource_inventory"]["requested_by_node"]["b"][RESOURCE] = 1
    else:
        data["nodes"]["items"][1]["spec"]["unschedulable"] = True
    with pytest.raises(ValueError):
        attempt(inputs)


def test_poll_refreshes(inputs, tmp_path, monkeypatch):
    _, data, _, dep, obj = inputs
    snapshot = tmp_path / "latest.json"
    snapshot.write_text(json.dumps(data["snapshot"]))
    monkeypatch.setattr(start.locality, "capture", lambda context, snap: dict(data, snapshot=snap))
    monkeypatch.setattr(start.time, "time", lambda: 101)
    monkeypatch.setattr(start.time, "sleep", lambda seconds: None)
    cmd = Mock(side_effect=[json.dumps(dep), "", "{}", json.dumps(dep), json.dumps(obj), "{}"])
    monkeypatch.setattr(start.subprocess, "check_output", cmd)
    assert start.main(["--execute", "--wait", "30", "--policy", str(EXAMPLES / "start.json"),
                       "--snapshot", str(snapshot), "--spec", str(EXAMPLES / "start.yaml")]) == 0
    assert [c.args[0][2] for c in cmd.call_args_list] == ["get", "get", "create", "get", "get", "patch"]
