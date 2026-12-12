import argparse
from copy import deepcopy
import json

import pytest

from rm_controller import route_plan as rp


@pytest.fixture
def scene():
    args = argparse.Namespace(context="lab", namespace="llm-serving", route="openai-route", path="/chat",
                              pool="chat-pool", service="chat-api", role="serve", model="example/test",
                              model_label="chat", generation=3)

    def obj(name, **fields):
        return dict(metadata=dict(namespace=args.namespace, name=name, uid=name, resourceVersion="5"), **fields)

    doc = dict(protocol="0.1", generation=3, updatedAt="2026-12-12T00:00:00Z", placement="topology",
               decisions=[dict(pool=args.pool, workload=dict(kind=args.role, model=args.model),
                               acceleratorIds=["a/other:0"])])
    labels = {rp.MODEL: args.model_label}
    cm = obj("airm-placement", data={"decisions.json": json.dumps(doc)})
    pool = obj(args.pool, apiVersion=rp.GROUP + "/v1",
               spec=dict(selector=dict(matchLabels=labels), targetPorts=[dict(number=8000)],
                         endpointPickerRef=dict(name="chat-epp", port=dict(number=9002))))
    epp = obj("chat-epp", spec=dict(ports=[dict(port=9002, name="grpc")]))
    ep = obj("slice", ports=[dict(port=9002, name="grpc")],
             endpoints=[dict(addresses=["192.0.2.1"], conditions=dict(ready=True))])
    ep["metadata"]["labels"] = {rp.SERVICE: "chat-epp"}
    pod = obj("chat-a", spec=dict(nodeName="a"), status=dict(phase="Running",
              conditions=[dict(type="Ready", status="True")]))
    pod["metadata"]["labels"] = labels.copy()
    rule = dict(matches=[dict(path=dict(type="PathPrefix", value="/chat"))],
                backendRefs=[dict(name=args.service, port=8000, kind="Service")],
                filters=[dict(type="URLRewrite", urlRewrite=dict(path=dict(type="ReplacePrefixMatch",
                                                                          replacePrefixMatch="/v1")))])
    args.gateway = "llm-d-gateway"
    parent = {"name": args.gateway}
    conditions = [dict(type=k, status="True", observedGeneration=4) for k in ("Accepted", "ResolvedRefs")]
    route = obj(args.route, spec=dict(parentRefs=[parent], rules=[{}, rule]),
                status=dict(parents=[dict(parentRef=parent, conditions=conditions)]))
    route["metadata"]["generation"] = 4
    objects = {"airm-placement": cm, args.route: route, args.pool: pool, "chat-epp": epp,
               "pods": {"items": [pod]}, "endpointslices.discovery.k8s.io": {"items": [ep]}}
    return args, objects


def plan(scene):
    args, objects = scene
    return rp.plan(args, lambda resource, obj=None, labels=None: objects[obj or resource])


def test_patch_and_replay(scene):
    args, objects = scene
    original = deepcopy(objects)
    result = plan(scene)
    assert result["ready_pods"] == ["chat-a"] and objects == original
    patch = result["patch"]
    assert [p["op"] for p in patch] == ["test"] * 4 + ["replace"]
    assert patch[-1]["path"] == "/spec/rules/1/backendRefs"
    assert patch[-1]["value"] == [{"group": rp.GROUP, "kind": "InferencePool", "name": args.pool}]
    objects[args.route]["spec"]["rules"][1]["backendRefs"] = patch[-1]["value"]
    assert plan(scene)["patch"] == []


@pytest.mark.parametrize("case", ["path", "split", "duplicate", "matches", "header", "cross", "service",
                                  "model", "role", "generation", "label", "offnode", "deleting", "notready",
                                  "wrongport", "open", "noepp", "terminating", "partial", "wrongnamespace"])
def test_refusal(scene, case):
    args, objects = scene
    rules = objects[args.route]["spec"]["rules"]
    rule = rules[1]
    pod = objects["pods"]["items"][0]
    ref = objects[args.pool]["spec"]["endpointPickerRef"]
    ep = objects["endpointslices.discovery.k8s.io"]["items"][0]
    if case == "path":
        args.path = "/"
    elif case == "split":
        rule["backendRefs"].append(dict(name="other"))
    elif case == "duplicate":
        rules.append(deepcopy(rule))
    elif case == "matches":
        rule["matches"].append({})
    elif case == "header":
        rule["matches"][0]["headers"] = [{}]
    elif case == "cross":
        rule["backendRefs"][0]["namespace"] = "other"
    elif case == "service":
        args.service = "other"
    elif case == "model":
        args.model = "other"
    elif case == "role":
        pod["metadata"]["labels"][rp.ROLE] = "prefill"
    elif case == "generation":
        args.generation += 1
    elif case == "label":
        args.model_label = "other"
    elif case == "offnode":
        pod["spec"]["nodeName"] = "b"
    elif case == "deleting":
        pod["metadata"]["deletionTimestamp"] = "now"
    elif case == "notready":
        pod["status"]["conditions"] = []
    elif case == "wrongport":
        ref["port"]["number"] = 8080
    elif case == "open":
        ref["failureMode"] = "FailOpen"
    elif case == "noepp":
        ep["endpoints"] = []
    elif case == "terminating":
        ep["endpoints"][0]["conditions"]["terminating"] = True
    elif case == "partial":
        objects["pods"]["metadata"] = {"continue": "more"}
    else:
        ep["metadata"]["namespace"] = "other"
    with pytest.raises(ValueError):
        plan(scene)


def test_cli_reads_only_and_rejects_changes(scene, monkeypatch, capsys):
    args, objects = scene
    calls = []

    def get(cmd, timeout):
        assert cmd[:5] == ["kubectl", "--context=lab", "-n", "llm-serving", "get"]
        calls.append(cmd)
        key = cmd[5] if "-l" in cmd else cmd[6]
        obj = deepcopy(objects[key])
        if len(calls) == 7:
            obj["metadata"]["resourceVersion"] = "6"
        return json.dumps(obj)

    monkeypatch.setattr(rp.subprocess, "check_output", get)
    with pytest.raises(SystemExit) as err:
        rp.main([s for k, v in vars(args).items() for s in ("--" + k.replace("_", "-"), str(v))])
    assert err.value.code == 2 and "placement changed" in capsys.readouterr().err


@pytest.mark.parametrize("case", ["stale", "wrong", "unresolved", "multiple"])
def test_source_gateway(scene, case):
    args, objects = scene
    route = objects[args.route]
    if case == "stale":
        route["metadata"]["generation"] += 1
    elif case == "wrong":
        args.gateway = "other"
    elif case == "unresolved":
        route["status"]["parents"][0]["conditions"][1]["status"] = "False"
    else:
        route["spec"]["parentRefs"].append({"name": "another"})
    with pytest.raises(ValueError):
        plan(scene)


def test_rerun_reports_pending_gateway(scene):
    args, objects = scene
    route = objects[args.route]
    route["spec"]["rules"][1]["backendRefs"] = plan(scene)["patch"][-1]["value"]
    route["metadata"]["generation"] += 1
    result = plan(scene)
    assert result["action"] == "already_routed" and result["current_gateway_status"] == "unknown"
