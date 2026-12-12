import json
from unittest.mock import patch

import pytest
from rm_core import k8s

from rm_controller import locality
from test_controller import rngd
from test_health import node

TARGET = "v-0123456789abcdef/b-0123456789ab"
RESOURCE = "example.org/card"
KIND = "furiosa.RNGD"


def spec():
    return {"pools": [{"pool": "chat", "model": "example/test", "kv_transport": "shm",
                       "prefill": {"accelerator": KIND}, "decode": {"accelerator": KIND}}]}


def bundle():
    hosts = ["a", "b"]
    sources = ["nodes", "inventory", "onggi"]
    return {"captured_at": 100, "context": "lab",
            "nodes": {"items": [node(n) for n in hosts]},
            "profiles": {"items": [k8s.accelerator_profile(rngd(n, i)) for n in hosts for i in range(2)]},
            "snapshot": {"schema": "lmd-top/agent-state/v2", "kubernetes_context": "lab",
                         "sources": {k: {"last_success_at": 100} for k in sources},
                         "source_states": {k: "fresh" for k in sources},
                         "resource_inventory": {"state": "fresh", "last_success_at": 100,
                                                "allocatable_by_node": {n: {RESOURCE: 2} for n in hosts},
                                                "requested_by_node": {n: {RESOURCE: 0} for n in hosts}},
                         "onggi": {"target": TARGET, "nodes": {"a": "not_reported", "b": "cool"},
                                   "recommended_node": "a"}}}


def compare(data, request=None):
    return locality.compare(request or spec(), data, context="lab", target=TARGET, resource=RESOURCE,
                            now=101, draft=True)


def test_compare_fresh_placements_without_copying_external_recommendation():
    data = bundle()
    before = json.dumps(data)
    result = compare(data)
    assert result["baseline_node"] == "a" and result["suggested_node"] == "b"
    assert result["action"] == "reuse" and "reservation_draft" not in result
    assert json.dumps(data) == before


@pytest.mark.parametrize("state", ["stale_scan", "preparing", "error", "ambiguous", "no_agent", "failed"])
def test_unavailable_cache_never_gets_a_reservation(state):
    data = bundle()
    data["snapshot"]["onggi"]["nodes"]["b"] = state
    result = compare(data)
    assert result["suggested_node"] == "a"
    draft = result["reservation_draft"]
    assert draft["kind"] == "OnggiPrefetch"
    assert draft["spec"] == {"nodes": ["a"], "variantID": TARGET[:18], "buildID": TARGET[19:],
                             "deadline": "1970-01-01T00:16:41Z", "end": "1970-01-01T01:01:41Z"}


@pytest.mark.parametrize("stamp", [None, False, 102, -100])
@pytest.mark.parametrize("key", ["nodes", "inventory", "onggi"])
def test_invalid_timestamps_fail_closed(key, stamp):
    data = bundle()
    data["snapshot"]["sources"][key]["last_success_at"] = stamp
    with pytest.raises(ValueError):
        compare(data)


def test_context_and_pin_are_constraints():
    data = bundle()
    data["snapshot"]["kubernetes_context"] = "other"
    with pytest.raises(ValueError, match="context"):
        compare(data)
    with patch("subprocess.check_output") as run, pytest.raises(ValueError):
        locality.capture("lab", data["snapshot"])
    run.assert_not_called()
    data = bundle()
    data["snapshot"]["onggi"]["target"] = TARGET[:-1] + "0"
    with pytest.raises(ValueError, match="pin"):
        compare(data)


@pytest.mark.parametrize("used", [True, None, -1, 1, 3])
def test_unavailable_node_and_insufficient_or_unknown_capacity(used):
    data = bundle()
    data["nodes"]["items"][0] = node("a", DiskPressure=True)
    data["snapshot"]["resource_inventory"]["requested_by_node"]["b"][RESOURCE] = used
    result = compare(data)
    assert result["action"] == "unplaced" and "reservation_draft" not in result


def test_serve_and_loopback_count_only_required_units():
    data = bundle()
    data["profiles"]["items"][-1]["status"] = {"healthy": False}
    assert compare(data)["suggested_node"] == "a"
    req = spec()
    req["pools"][0]["kv_transport"] = "loopback"
    assert compare(data, req)["suggested_node"] == "b"
    serve = {"pools": [{"pool": "chat", "serve": {"accelerator": KIND}, "model": "example/test"}]}
    assert compare(data, serve)["units"] == 1
    data["profiles"]["items"].append(data["profiles"]["items"][0])
    with pytest.raises(ValueError, match="duplicate"):
        compare(data)


def test_cli_offline_has_no_cluster_access(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(locality.time, "time", lambda: 101)
    for name, obj in (("spec", spec()), ("bundle", bundle())):
        (tmp_path / name).write_text(json.dumps(obj))
    with patch("subprocess.check_output") as run:
        assert locality.main(["--spec", str(tmp_path/"spec"), "--bundle", str(tmp_path/"bundle"),
                              "--context", "lab", "--resource", RESOURCE, "--target", TARGET]) == 0
        run.assert_not_called()
    assert json.loads(capsys.readouterr().out)["suggested_node"] == "b"


def test_capture_read_permissions_and_exclusive_save(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(locality.time, "time", lambda: 101)
    data = bundle()
    (tmp_path / "spec").write_text(json.dumps(spec()))
    (tmp_path / "snap").write_text(json.dumps(data["snapshot"]))
    saved = tmp_path / "private"
    args = ["--spec", str(tmp_path/"spec"), "--snapshot", str(tmp_path/"snap"), "--context", "lab",
            "--resource", RESOURCE, "--target", TARGET, "--save-bundle", str(saved)]
    reads = [json.dumps(data[k]) for k in ("nodes", "profiles")]
    with patch("subprocess.check_output", side_effect=reads * 2) as run:
        assert locality.main(args) == 0
        assert all(c.args[0][:3] == ["kubectl", "--context=lab", "get"] for c in run.call_args_list)
        assert saved.stat().st_mode & 0o077 == 0
        assert compare(json.loads(saved.read_text()))["suggested_node"] == "b"
        with pytest.raises(SystemExit):
            locality.main(args)


def test_conflicting_resource_or_incomplete_list_rejected():
    data = bundle()
    data["snapshot"]["onggi"]["resource"] = "other.org/card"
    with pytest.raises(ValueError, match="resource mismatch"):
        compare(data)
    data = bundle()
    data["profiles"]["metadata"] = {"continue": "next"}
    with pytest.raises(ValueError, match="incomplete"):
        compare(data)
