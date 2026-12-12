"""One reconciliation of a pinned, single-replica cold start. Read-only by default."""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import time
from datetime import datetime
from pathlib import Path

import yaml

from . import apply, controller, locality, rollout

PREFIX = "airm.ai-computing.io/"
PREFETCH = "onggiprefetches.onggi.io"


def _number(value):
    if type(value) is not int or value < 0:
        raise ValueError("expected a nonnegative integer")
    return value


def _name(value):
    if not re.fullmatch(r"[a-z0-9](?:[-a-z0-9]{0,61}[a-z0-9])?", value):
        raise ValueError("invalid DNS label")
    return value


def select(spec, data, policy, now, pinned=None):
    """Restrict topology candidates before ranking cache, then estimated cost and power."""
    kind, count = locality._request(spec)
    pool = spec["pools"][0]
    if ("serve" not in pool or policy["schema"] != "ai-rm/start/v1"
            or count > _number(policy["max_units"]) or not policy["context"]
            or data["snapshot"]["onggi"].get("resource") != policy["resource"]
            or any(not pool[k] or policy[k] != pool[k] for k in ("pool", "model"))
            or kind != policy["accelerator"]):
        raise ValueError("request outside policy")
    results = []
    hosts = locality._items(data["nodes"])
    base = locality.compare(spec, data, context=policy["context"], target=policy["target"],
                            resource=policy["resource"], now=now, draft=True)
    labels = [h["metadata"].get("labels", {}).get(apply.HOSTNAME) for h in hosts]
    for name, metrics in policy["nodes"].items():
        watts = count * _number(metrics["watts_per_unit"])
        cost = count * _number(metrics["millicents_per_unit_hour"])
        if watts > _number(policy["max_watts"]) or cost > _number(policy["max_millicents_hour"]):
            continue
        if pinned is not None and name != pinned:
            continue
        if labels.count(name) != 1 or not any(
                h["metadata"]["name"] == name and h["metadata"].get("labels", {}).get(apply.HOSTNAME) == name
                for h in hosts):
            continue
        state = base["nodes"].get(name)
        if state in ("cool", "not_reported"):
            results.append((state != "cool", cost, watts, name))
    if not results:
        raise ValueError("no eligible node within policy")
    cold, cost, watts, name = min(results)
    return dict(node=name, cold=cold, millicents_hour=cost, watts=watts, units=count)


def check_deployment(dep, policy, units):
    meta, spec = dep["metadata"], dep["spec"]
    ann = meta["annotations"]
    pod = spec["template"]["spec"]
    if (meta.get("deletionTimestamp") or not meta.get("resourceVersion") or spec.get("paused")
            or meta["namespace"] != policy["namespace"] or meta["name"] != policy["deployment"]
            or apply.POOL_ANNOTATION in ann or pod.get("nodeName") or pod.get("initContainers")
            or len(pod["containers"]) != 1 or spec["replicas"] != 0
            or dep.get("status", {}).get("replicas", 0) != 0):
        raise ValueError("expected a dedicated dormant Deployment")
    for key in ("pool", "model", "target", "accelerator"):
        if ann.get(PREFIX + "start-" + key) != policy[key]:
            raise ValueError("missing or incorrect start annotation: " + key)
    resources = pod["containers"][0]["resources"]
    for field in ("limits", "requests"):
        if str(resources[field].get(policy["resource"])) != str(units):
            raise ValueError("resource count mismatch")


def ready(obj, target, node, now):
    meta, spec, status = obj["metadata"], obj["spec"], obj.get("status", {})
    variant, build = target.split("/")
    end = datetime.fromisoformat(spec["end"].replace("Z", "+00:00"))
    if (meta.get("deletionTimestamp") or end.tzinfo is None or end.timestamp() <= now + 60
            or spec["nodes"] != [node] or spec["variantID"] != variant or spec["buildID"] != build):
        raise ValueError("expired, terminating or mismatched reservation")
    if status.get("phase") in ("Missed", "Released"):
        raise ValueError("reservation no longer usable")
    rows = status.get("nodes", [])
    return (status.get("phase") == "Ready" and _number(meta["generation"]) > 0
            and status.get("observedGeneration") == meta["generation"] and len(rows) == 1
            and rows[0].get("state") == "Ready" and rows[0]["node"] == node
            and rows[0]["variantID"] == variant and rows[0]["buildID"] == build)


def reconcile(spec, data, policy, run, *, execute=False, now=None, rollout_timeout=0, rollback=False):
    if not 0 <= rollout_timeout <= 3600 or (rollout_timeout and not execute) or (rollback and not rollout_timeout):
        raise ValueError("rollout monitoring requires execution and rollback requires monitoring")
    namespace, deployment, reservation = [_name(policy[k]) for k in ("namespace", "deployment", "reservation")]
    dep_args = ["-n", namespace, "deployment", deployment]
    dep = run("get", *dep_args)
    check_deployment(dep, policy, locality._request(spec)[1])
    if rollout_timeout:
        rollout.identity(dep)
    obj = run("get", PREFETCH, reservation, "--ignore-not-found")
    now = int(time.time()) if now is None else now
    plan = select(spec, data, policy, now, obj["spec"]["nodes"][0] if obj else None)
    node = plan["node"]
    selector = dep["spec"]["template"]["spec"].get("nodeSelector", {})
    if selector.get(apply.HOSTNAME, node) != node:
        raise ValueError("conflicting hostname selector")
    if not obj:
        draft = locality._draft(policy["target"], node, now)
        draft["metadata"] = {"name": reservation}
        if execute:
            run("create", "-f", "-", stdin=json.dumps(draft))
        return dict(plan, action="created" if execute else "would_create", reservation=draft)
    if not ready(obj, policy["target"], node, now) or plan["cold"]:
        return dict(plan, action="waiting")
    patch = {"metadata": {"resourceVersion": dep["metadata"]["resourceVersion"]},
             "spec": {"replicas": 1, "template": {"spec": {"nodeSelector": {apply.HOSTNAME: node}}}}}
    result = dict(plan, action="patched" if execute else "would_patch", patch=patch)
    if execute:
        started = run("patch", *dep_args, "--type=merge", "-p", json.dumps(patch))
        if rollout_timeout:
            result.update(rollout.monitor(dep, started, node, run, dep_args, rollout_timeout, rollback))
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("policy", "snapshot", "spec"):
        parser.add_argument("--" + arg, type=Path, required=True)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--wait", type=int, default=0, help="poll for readiness for up to 900 seconds")
    parser.add_argument("--rollout-timeout", type=int, default=0,
                        help="after activation, observe Deployment availability for up to 3600 seconds")
    parser.add_argument("--rollback-on-failure", action="store_true",
                        help="restore dormant settings on confirmed ProgressDeadlineExceeded only")
    args = parser.parse_args(argv)
    if not 0 <= args.rollout_timeout <= 3600 or (args.rollout_timeout and not args.execute):
        parser.error("--rollout-timeout requires --execute and 1..3600 seconds")
    if args.rollback_on_failure and not args.rollout_timeout:
        parser.error("--rollback-on-failure requires --rollout-timeout")
    if not 0 <= args.wait <= 900 or (args.wait and not args.execute):
        parser.error("--wait requires --execute and a duration of 1..900 seconds")
    try:
        policy = json.loads(args.policy.read_text(encoding="utf-8"))
        context = policy["context"]

        def run(*cmd, stdin=None):
            output = subprocess.check_output(["kubectl", "--context=" + context, *cmd,
                                              "-o", "json", "--request-timeout=15s"],
                                             input=stdin, text=True, timeout=20)
            return json.loads(output) if output.strip() else None

        spec = controller.load_spec(str(args.spec))
        until = time.monotonic() + args.wait
        while True:
            data = locality.capture(context, json.loads(args.snapshot.read_text(encoding="utf-8")))
            result = reconcile(spec, data, policy, run, execute=args.execute,
                               rollout_timeout=args.rollout_timeout, rollback=args.rollback_on_failure)
            if result["action"] not in ("created", "waiting") or time.monotonic() + 5 >= until:
                break
            time.sleep(5)
    except (ValueError, TypeError, KeyError, IndexError, AttributeError, OSError,
            subprocess.SubprocessError, yaml.YAMLError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, indent=2))
    if result.get("rollout") in ("deadline_exceeded", "ownership_lost", "timeout"):
        return 4
    return 3 if result["action"] in ("created", "waiting") else 0


if __name__ == "__main__":
    raise SystemExit(main())
