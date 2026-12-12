"""Read-only, single-pool comparison of topology and build-local placement."""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path

import yaml

from . import controller, kube
from .policy import HOST_LOCAL, healthy, kind_of

PIN = re.compile(r"v-[0-9a-f]{16}/b-[0-9a-f]{12}")


def _items(obj):
    if obj.get("metadata", {}).get("continue") or not isinstance(obj["items"], list):
        raise ValueError("incomplete resource list")
    return obj["items"]


def capture(context, snapshot):
    """Read only the two cluster-scoped lists in the supplied context."""
    if not context or snapshot.get("kubernetes_context") != context:
        raise ValueError("Kubernetes context mismatch")
    result = {"context": context, "snapshot": snapshot, "captured_at": int(time.time())}
    for key, resource in (("nodes", "nodes"), ("profiles", "acceleratorprofiles.airm.ai-computing.io")):
        raw = subprocess.check_output(["kubectl", "--context=" + context, "get", resource,
                                       "-o", "json", "--request-timeout=15s"], timeout=20)
        result[key] = json.loads(raw)
    return result


def _fresh(stamp, now, age):
    return type(stamp) is int and 0 <= now - stamp <= age


def _observations(bundle, context, target, now, age):
    snap = bundle["snapshot"]
    if not context or context != bundle["context"] or context != snap["kubernetes_context"]:
        raise ValueError("Kubernetes context mismatch")
    if snap["schema"] != "lmd-top/agent-state/v2" or not _fresh(bundle["captured_at"], now, age):
        raise ValueError("unsupported schema or expired capture")
    for source in ("inventory", "nodes", "onggi"):
        status = snap["sources"][source]
        if (snap["source_states"][source] != "fresh" or status.get("error") or status.get("unsupported")
                or not _fresh(status["last_success_at"], now, age)):
            raise ValueError(f"stale or inconsistent source: {source}")
    inventory = snap["resource_inventory"]
    if (inventory["state"] != "fresh"
            or inventory["last_success_at"] != snap["sources"]["inventory"]["last_success_at"]
            or not _fresh(inventory["last_success_at"], now, age)):
        raise ValueError("inconsistent inventory")
    if not PIN.fullmatch(target) or snap["onggi"]["target"] != target:
        raise ValueError("exact variant/build pin required")
    return inventory, snap["onggi"]["nodes"]


def _request(spec):
    pools = spec["pools"]
    if len(pools) != 1 or spec.get("placement", "topology") != "topology":
        raise ValueError("provide one topology pool")
    pool = pools[0]
    if "serve" in pool:
        roles = ["serve"]
    elif pool["kv_transport"] in HOST_LOCAL:
        roles = ["prefill", "decode"]
    else:
        raise ValueError("only host-local P/D or aggregated serve is supported")
    kinds = {(pool[r] or {}).get("accelerator") for r in roles}
    if len(kinds) != 1 or not all(kinds):
        raise ValueError("one explicit accelerator kind per build is required")
    raw = [pool[r].get("count", 1) for r in roles]
    if any(type(v) is not int and not (isinstance(v, str) and v.isdecimal()) for v in raw):
        raise ValueError("invalid role count")
    counts = list(map(int, raw))
    if min(counts) < 1:
        raise ValueError("invalid role count")
    sharing = len(roles) == 2 and pool["kv_transport"] == "loopback"
    return kinds.pop(), max(counts) if sharing else sum(counts)


def _draft(target, node, now):
    variant, build = target.split("/")
    def utc(delay):
        return datetime.fromtimestamp(now + delay, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {"apiVersion": "onggi.io/v1alpha1", "kind": "OnggiPrefetch",
            "metadata": {"generateName": "airm-review-"},
            "spec": {"variantID": variant, "buildID": build, "nodes": [node],
                     "deadline": utc(900), "end": utc(3600)}}


def compare(spec, bundle, *, context, target, resource, now, max_age=120, draft=False):
    """Compare two fresh placements without assuming individual requested card identities."""
    if not resource or not 1 <= max_age <= 900:
        raise ValueError("provide a resource and a maximum age of 1..900 seconds")
    kind, units = _request(spec)
    inv, states = _observations(bundle, context, target, now, max_age)
    key = bundle["snapshot"]["onggi"].get("resource")
    if key and key != resource:
        raise ValueError("snapshot resource mismatch")
    nodes = _items(bundle["nodes"])
    blocked = kube._unschedulable(nodes)
    by_node = {}
    for obj in nodes:
        name = obj["metadata"]["name"]
        if not name or name in by_node:
            raise ValueError("invalid or duplicate node")
        by_node[name] = []
        if obj["metadata"].get("deletionTimestamp"):
            blocked.add(name)
    seen = set()
    for obj in _items(bundle["profiles"]):
        card = kube.profile(obj)
        if card.id in seen:
            raise ValueError("duplicate accelerator ID")
        seen.add(card.id)
        if (card.node in by_node and kind_of(card) == kind and healthy(card)
                and not obj["metadata"].get("deletionTimestamp")):
            by_node[card.node].append(card)

    reasons, eligible = {}, []
    for name, cards in sorted(by_node.items()):
        cap = inv["allocatable_by_node"].get(name, {}).get(resource)
        used = inv["requested_by_node"].get(name, {}).get(resource)
        if name in blocked:
            reasons[name] = "node_unavailable"
        elif len(cards) < units:
            reasons[name] = "insufficient_healthy_profiles"
        elif any(type(v) is not int or v < 0 for v in (cap, used)):
            reasons[name] = "unknown_capacity"
        elif min(cap, len(cards)) - used < units:
            reasons[name] = "insufficient_capacity"
        elif states.get(name) not in ("cool", "not_reported"):
            reasons[name] = "cache_unavailable"
        else:
            reasons[name] = states[name]
            # The policy sees a cap on usable units. These representative
            # profiles never leave this calculation as device assignments.
            eligible.extend(sorted(cards, key=lambda a: a.id)[:min(cap, len(cards)) - used])

    def choose(cards):
        if not cards:
            return None
        entries, unplaced = controller.plan(spec, cards, set())
        hosts = {name for d in entries for name in d.nodes}
        return next(iter(hosts)) if not unplaced and len(hosts) == 1 else None

    baseline = choose(eligible)
    preferred = choose([a for a in eligible if states[a.node] == "cool"]) or baseline
    pool = spec["pools"][0]
    result = {"schema": "ai-rm/locality/v1", "context": context, "pool": pool["pool"],
              "model": pool["model"], "target": target, "accelerator": kind, "resource": resource,
              "units": units, "nodes": reasons, "baseline_node": baseline, "suggested_node": preferred,
              "action": "unplaced" if not preferred else ("reuse" if states[preferred] == "cool" else "prefetch")}
    if draft and result["action"] == "prefetch":
        result["reservation_draft"] = _draft(target, preferred, now)
    return result


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    for field in ("spec", "context", "target", "resource"):
        p.add_argument("--" + field, required=True)
    source = p.add_mutually_exclusive_group(required=True)
    source.add_argument("--bundle", type=Path, help="offline JSON capture")
    source.add_argument("--snapshot", type=Path, help="lmd-top JSON plus read-only kubectl queries")
    p.add_argument("--save-bundle", type=Path, help="save the --snapshot capture privately to a new file")
    p.add_argument("--max-age", type=int, default=120)
    p.add_argument("--draft-prefetch", action="store_true", help="include an unapplied reservation for review")
    args = p.parse_args(argv)
    try:
        if args.save_bundle and not args.snapshot:
            p.error("--save-bundle requires --snapshot")
        spec = controller.load_spec(args.spec)
        data = json.loads((args.bundle or args.snapshot).read_text(encoding="utf-8"))
        bundle = data if args.bundle else capture(args.context, data)
        result = compare(spec, bundle, context=args.context, target=args.target, resource=args.resource,
                         now=int(time.time()), max_age=args.max_age, draft=args.draft_prefetch)
        if args.save_bundle:
            fd = os.open(args.save_bundle, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump(bundle, stream)
    except (ValueError, TypeError, KeyError, AttributeError, OSError, subprocess.SubprocessError, yaml.YAMLError) as exc:
        p.error(str(exc))
    print(json.dumps(result, indent=2, sort_keys=True))
    return int(result["suggested_node"] is None)


if __name__ == "__main__":
    raise SystemExit(main())
