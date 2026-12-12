"""Read-only preflight for a single llm-d Gateway PathPrefix handoff."""
import argparse
import json
import re
import subprocess

from . import document

GROUP = "inference.networking.k8s.io"
MODEL = "llm-d.ai/model"
ROLE = "llm-d.ai/role"
SERVICE = "kubernetes.io/service-name"


def require(ok, message):
    if not ok:
        raise ValueError(message)


def one(items, message):
    require(len(items) == 1, message)
    return items[0]


def name(value):
    require(re.fullmatch(r"[a-z0-9](?:[-a-z0-9]{0,61}[a-z0-9])?", value), "expected DNS label")
    return value


def client(context, namespace):
    require(context.strip(), "explicit context required")
    name(namespace)

    def read(resource, obj=None, labels=None):
        cmd = ["kubectl", "--context=" + context, "-n", namespace, "get", resource]
        if obj:
            cmd.append(name(obj))
        if labels:
            cmd += ["-l", ",".join(k + "=" + v for k, v in sorted(labels.items()))]
        cmd += ["-o", "json", "--request-timeout=10s"]
        return json.loads(subprocess.check_output(cmd, timeout=15))

    return read


def route_patch(route, path, service, pool):
    require(re.fullmatch(r"/[A-Za-z0-9_-]+(?:/[A-Za-z0-9_-]+)*", path), "expected a non-root prefix")
    rules = route["spec"]["rules"]
    matches = [(i, match) for i, rule in enumerate(rules) for match in rule.get("matches", [])
               if match.get("path", {}).get("value", "").rstrip("/") == path]
    i, match = one(matches, "missing or ambiguous path")
    rule = rules[i]
    require(len(rule["matches"]) == 1 and match == {"path": {"type": "PathPrefix", "value": path}},
            "expected a single unconditional PathPrefix")
    refs = rule["backendRefs"]
    ref = one(refs, "refuse weighted or multiple backends")
    require(not set(ref) - {"group", "kind", "name", "port", "weight"}
            and ref.get("weight", 1) > 0, "unsupported or disabled backend")
    target = {"group": GROUP, "kind": "InferencePool", "name": pool}
    if {k: v for k, v in ref.items() if k != "weight"} == target:
        return []
    require(ref.get("group", "") == "" and ref.get("kind", "Service") == "Service"
            and ref["name"] == service, "unexpected source Service")
    meta = route["metadata"]
    require(meta.get("resourceVersion") and meta.get("uid"), "missing route identity")
    at = f"/spec/rules/{i}"
    return [{"op": "test", "path": "/metadata/" + k, "value": meta[k]} for k in ("uid", "resourceVersion")] + [
        {"op": "test", "path": at + "/matches", "value": rule["matches"]},
        {"op": "test", "path": at + "/backendRefs", "value": refs},
        {"op": "replace", "path": at + "/backendRefs", "value": [target]}]


def gateway_status(route, gateway):
    """Only count conditions observed for this route generation and parent."""
    def matches(ref):
        return (ref.get("group", "gateway.networking.k8s.io") == "gateway.networking.k8s.io"
                and ref.get("kind", "Gateway") == "Gateway" and ref["name"] == gateway
                and ref.get("namespace", route["metadata"]["namespace"]) == route["metadata"]["namespace"])

    parent = one(route["spec"]["parentRefs"], "expected one Gateway parent")
    require(matches(parent), "wrong Gateway parent")
    parents = [p for p in route.get("status", {}).get("parents", []) if matches(p["parentRef"])
               and all(p["parentRef"].get(k) == parent.get(k) for k in ("sectionName", "port"))]
    if len(parents) != 1:
        return "unknown"
    conditions = {c["type"]: c["status"] for c in parents[0].get("conditions", [])
                  if c.get("observedGeneration") == route["metadata"]["generation"]}
    flags = [conditions.get(k) for k in ("Accepted", "ResolvedRefs")]
    if "False" in flags:
        return "rejected"
    return "accepted" if flags == ["True", "True"] else "unknown"


def plan(args, read):
    def get(resource, key):
        item = read(resource, name(key))
        meta = item["metadata"]
        require(meta["namespace"] == args.namespace and meta["name"] == key and not meta.get("deletionTimestamp"),
                "wrong object or terminating: " + key)
        return item

    def selected(resource, labels):
        data = read(resource, labels=labels)
        require(not data.get("metadata", {}).get("continue"), "incomplete list")
        for item in data["items"]:
            meta = item["metadata"]
            require(meta["namespace"] == args.namespace and labels.items() <= meta["labels"].items(),
                    "inconsistent selector result")
            if not meta.get("deletionTimestamp"):
                yield item

    cm = get("configmap", document.CONFIGMAP)
    doc = document.parse(cm)
    require(args.generation == doc.generation > 0, "placement generation mismatch")
    decision = one([d for d in doc.decisions if d.pool == args.pool and d.workload.kind == args.role],
                   "need one placement for this pool and role")
    require(decision.nodes and args.model and decision.workload.model == args.model, "empty or wrong model placement")
    pool = get("inferencepools." + GROUP, args.pool)
    require(pool["apiVersion"] == GROUP + "/v1", "expected v1 InferencePool")
    spec = pool["spec"]
    labels = spec["selector"]["matchLabels"]
    require(set(spec["selector"]) == {"matchLabels"} and labels, "need nonempty matchLabels only")
    port = one(spec["targetPorts"], "need one serving port")["number"]
    require(1 <= port <= 65535, "invalid serving port")
    ref = spec["endpointPickerRef"]
    require(ref.get("kind", "Service") == "Service" and not ref.get("group") and not ref.get("namespace")
            and ref.get("failureMode", "FailClose") == "FailClose", "need a local fail-closed EPP")
    epp = get("service", ref["name"])
    epp_port = one([p for p in epp["spec"]["ports"] if p["port"] == ref["port"]["number"]
                    and p.get("protocol", "TCP") == "TCP"], "EPP port mismatch")
    slices = selected("endpointslices.discovery.k8s.io", {SERVICE: ref["name"]})
    ready = [ep for s in slices if any(p.get("name") == epp_port.get("name") and p.get("port")
                                       and p.get("protocol", "TCP") == "TCP" for p in s["ports"])
             for ep in s["endpoints"] if ep.get("addresses") and ep["conditions"].get("ready") is True
             and not ep["conditions"].get("terminating")]
    require(ready, "no ready EPP endpoint")
    pods = []
    for pod in selected("pods", labels):
        meta, status = pod["metadata"], pod.get("status", {})
        require(args.model_label and meta["labels"].get(MODEL) == args.model_label
                and meta["labels"].get(ROLE, "serve") == args.role, "pool mixes models or roles")
        if status.get("phase") != "Running" or not any(c["type"] == "Ready" and c["status"] == "True"
                                                       for c in status.get("conditions", [])):
            continue
        require(pod["spec"]["nodeName"] in decision.nodes, "ready pod outside placement")
        pods.append(meta["name"])
    require(pods, "no ready serving pod")
    route = get("httproutes.gateway.networking.k8s.io", args.route)
    status = gateway_status(route, args.gateway)
    patch = route_patch(route, args.path, args.service, args.pool)
    require(not patch or status == "accepted", "source route not confirmed by Gateway")
    require(get("configmap", document.CONFIGMAP)["metadata"]["resourceVersion"] == cm["metadata"]["resourceVersion"],
            "placement changed during planning")
    return {"schema": "ai-rm/route-plan/v1", **vars(args), "epp": ref["name"], "port": port,
            "current_gateway_status": status, "ready_pods": sorted(pods),
            "action": "review" if patch else "already_routed", "patch": patch}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("context", "namespace", "route", "gateway", "path", "service", "pool", "model", "model-label"):
        parser.add_argument("--" + key, required=True)
    parser.add_argument("--role", choices=("serve", "decode"), required=True)
    parser.add_argument("--generation", required=True, type=int)
    args = parser.parse_args(argv)
    try:
        result = plan(args, client(args.context, args.namespace))
    except (KeyError, TypeError, AttributeError, ValueError, OSError, subprocess.SubprocessError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
