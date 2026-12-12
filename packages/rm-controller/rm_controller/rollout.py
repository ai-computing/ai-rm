"""Observe the exact single-replica revision created by ready_start."""
from __future__ import annotations

import json
import time
from copy import deepcopy

from .apply import HOSTNAME


def identity(dep):
    meta = dep["metadata"]
    if (not meta.get("uid") or not meta.get("resourceVersion") or meta.get("deletionTimestamp")
            or type(meta.get("generation")) is not int or meta["generation"] < 1):
        raise ValueError("expected a live Deployment UID, generation and resourceVersion")
    return meta["uid"], meta["generation"]


def state(dep):
    status = dep.get("status") or {}
    if status.get("observedGeneration") != dep["metadata"]["generation"]:
        return "pending"
    if any(c.get("type") == "Progressing" and c.get("status") == "False"
           and c.get("reason") == "ProgressDeadlineExceeded" for c in status.get("conditions", [])):
        return "deadline_exceeded"
    if (all(status.get(key) == 1 for key in ("replicas", "updatedReplicas", "readyReplicas", "availableReplicas"))
            and not status.get("unavailableReplicas") and not status.get("terminatingReplicas")):
        return "available"
    return "pending"


def monitor(before, started, node, run, dep_args, timeout, rollback):
    """Only restore the two fields changed by this invocation, on confirmed failure."""
    uid, previous = identity(before)
    expected = deepcopy(before["spec"])
    expected["replicas"] = 1
    selector = expected["template"]["spec"].setdefault("nodeSelector", {})
    original = selector.get(HOSTNAME)
    selector[HOSTNAME] = node
    generation = previous + 1
    result = {"generation": generation, "rollback": "none"}
    deadline = time.monotonic() + timeout
    current = started
    while True:
        meta = current["metadata"]
        if (meta.get("deletionTimestamp") or meta.get("uid") != uid or meta.get("generation") != generation
                or current["spec"] != expected or not meta.get("resourceVersion")):
            return dict(result, rollout="ownership_lost")
        outcome = state(current)
        if outcome != "pending":
            break
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return dict(result, rollout="timeout")
        time.sleep(min(5, remaining))
        current = run("get", *dep_args)

    if outcome == "deadline_exceeded" and rollback:
        restore = {"metadata": {"resourceVersion": meta["resourceVersion"]}, "spec": {"replicas": 0}}
        if original is None:
            restore["spec"]["template"] = {"spec": {"nodeSelector": {HOSTNAME: None}}}
        run("patch", *dep_args, "--type=merge", "-p", json.dumps(restore))
        result["rollback"] = "patch_accepted"
    return dict(result, rollout=outcome)
