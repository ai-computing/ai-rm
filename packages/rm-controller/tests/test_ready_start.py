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


@pytest.fixture
def revision(inputs, monkeypatch):
    from copy import deepcopy

    monkeypatch.setattr(start.time, "sleep", lambda seconds: None)
    dep = inputs[3]
    dep["metadata"].update(uid="uid-1", generation=6)
    dep["spec"]["template"]["spec"]["nodeSelector"] = {"zone": "west"}
    current = deepcopy(dep)
    current["metadata"].update(generation=7, resourceVersion="20")
    current["spec"]["replicas"] = 1
    current["spec"]["template"]["spec"]["nodeSelector"][start.apply.HOSTNAME] = "b"
    current["status"] = {"observedGeneration": 6, "replicas": 1, "updatedReplicas": 1,
                         "readyReplicas": 1, "availableReplicas": 1}
    latest = deepcopy(current)
    latest["metadata"]["resourceVersion"] = "25"
    latest["status"]["observedGeneration"] = 7
    return current, latest


def observe(inputs, revision, *, rollback=False, response=None):
    run = Mock(side_effect=[*inputs[3:], *revision, response])
    result = start.reconcile(*inputs[:3], run, execute=True, now=101, rollout_timeout=30, rollback=rollback)
    return result, run.call_args_list


def fail_progress(dep):
    dep["status"] = {"observedGeneration": 7, "conditions": [
        {"type": "Progressing", "status": "False", "reason": "ProgressDeadlineExceeded"}]}


def test_monitor_ignores_old_generation(inputs, revision):
    result, calls = observe(inputs, revision, rollback=True)
    assert result["rollout"] == "available" and result["rollback"] == "none"
    assert [call.args[0] for call in calls] == ["get", "get", "patch", "get"]


@pytest.mark.parametrize("key", ["replicas", "updatedReplicas", "readyReplicas", "availableReplicas",
                                 "unavailableReplicas", "terminatingReplicas"])
def test_partial_rollout(revision, key):
    latest = revision[1]
    latest["status"][key] = 2
    assert start.rollout.state(latest) == "pending"


@pytest.mark.parametrize("pinned", [True, False])
def test_restore_uses_latest_version(inputs, revision, pinned):
    if pinned:
        inputs[3]["spec"]["template"]["spec"]["nodeSelector"][start.apply.HOSTNAME] = "b"
    fail_progress(revision[1])
    result, calls = observe(inputs, revision, rollback=True)
    assert result["rollout"] == "deadline_exceeded" and result["rollback"] == "patch_accepted"
    assert calls[-1].args[:5] == ("patch", "-n", "team-a", "deployment", "chat")
    expected = {"replicas": 0}
    if not pinned:
        expected["template"] = {"spec": {"nodeSelector": {start.apply.HOSTNAME: None}}}
    assert json.loads(calls[-1].args[-1]) == {"metadata": {"resourceVersion": "25"}, "spec": expected}


def test_failure_is_read_only_by_default(inputs, revision):
    fail_progress(revision[1])
    result, calls = observe(inputs, revision)
    assert result["rollout"] == "deadline_exceeded" and len(calls) == 4


@pytest.mark.parametrize("key,value", [("uid", "replacement"), ("generation", 8), ("deletionTimestamp", "now"),
                                       ("resourceVersion", ""), ("replicas", 2)])
def test_never_restore_changed_revision(inputs, revision, key, value):
    latest = revision[1]
    latest["spec" if key == "replicas" else "metadata"][key] = value
    fail_progress(latest)
    result, calls = observe(inputs, revision, rollback=True)
    assert result["rollout"] == "ownership_lost" and len(calls) == 4


def test_no_rollback_for_stale_failure_or_timeout(inputs, revision, monkeypatch):
    fail_progress(revision[1])
    revision[1]["status"]["observedGeneration"] = 6
    monkeypatch.setattr(start.time, "monotonic", Mock(side_effect=[0, 1, 31]))
    result, calls = observe(inputs, revision, rollback=True)
    assert result["rollout"] == "timeout" and len(calls) == 4


def test_no_retry_after_conflict(inputs, revision):
    fail_progress(revision[1])
    with pytest.raises(start.subprocess.CalledProcessError):
        observe(inputs, revision, rollback=True, response=start.subprocess.CalledProcessError(1, "patch"))


@pytest.mark.parametrize("opts", [["--rollout-timeout", "10"], ["--execute", "--rollback-on-failure"],
                                  ["--execute", "--rollout-timeout", "3601"]])
def test_invalid_rollout_flags(opts):
    with pytest.raises(SystemExit) as err:
        start.main(["--spec", "x", "--policy", "y", "--snapshot", "z", *opts])
    assert err.value.code == 2


@pytest.mark.parametrize("failed,exit_code", [(True, 4), (False, 0)])
def test_rollout_cli(inputs, revision, monkeypatch, tmp_path, capsys, failed, exit_code):
    _, data, _, dep, obj = inputs
    snapshot = tmp_path / "snapshot.json"
    snapshot.write_text(json.dumps(data["snapshot"]))
    monkeypatch.setattr(start.locality, "capture", lambda context, snap: dict(data, snapshot=snap))
    monkeypatch.setattr(start.time, "time", lambda: 101)
    replies = [dep, obj, *revision]
    if failed:
        fail_progress(revision[1])
        replies.append({})
    cmd = Mock(side_effect=[json.dumps(x) for x in replies])
    monkeypatch.setattr(start.subprocess, "check_output", cmd)
    assert start.main(["--execute", "--rollout-timeout", "30", "--rollback-on-failure",
                       "--policy", str(EXAMPLES / "start.json"), "--snapshot", str(snapshot),
                       "--spec", str(EXAMPLES / "start.yaml")]) == exit_code
    result = json.loads(capsys.readouterr().out)
    assert result["rollout"] == ("deadline_exceeded" if failed else "available")
    assert result["rollback"] == ("patch_accepted" if failed else "none")
    assert cmd.call_count == len(replies)
