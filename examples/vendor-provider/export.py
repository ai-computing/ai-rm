"""Check one trusted provider and render a Kubernetes List for offline review."""
import argparse
import json
import re

from rm_core import k8s, registry
from rm_core.conformance import check_accelerator_provider
from rm_core.errors import NoHardware

LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")


def export(provider, kind, resource, shares):
    if not __debug__:
        raise ValueError("rm-core conformance requires assertions enabled")
    domain, _, name = resource.partition("/")
    if (not LABEL.fullmatch(name) or "." not in domain or len(domain) > 253
            or not all(LABEL.fullmatch(label) for label in domain.split("."))
            or domain in ("kubernetes.io", "k8s.io") or domain.endswith((".kubernetes.io", ".k8s.io"))):
        raise ValueError("expected vendor domain and lowercase device label")
    profiles = [k8s.accelerator_profile(a) for a in check_accelerator_provider(provider)
                if f"{a.vendor}.{a.model}" == kind]
    if not profiles:
        raise NoHardware("no matching devices")
    names = [obj["metadata"]["name"] for obj in profiles]
    if len(set(names)) != len(names):
        raise ValueError("profile name collision")
    quotas, tenants, allocated = [], set(), 0
    for share in shares:
        namespace, _, raw = share.partition("=")
        if not LABEL.fullmatch(namespace) or namespace in tenants or not re.fullmatch("[0-9]+", raw):
            raise ValueError("expected unique namespace=count")
        tenants.add(namespace)
        allocated += int(raw)
        quotas.append({"apiVersion": "v1", "kind": "ResourceQuota",
                       "metadata": {"namespace": namespace, "name": "airm." + resource.replace("/", ".")},
                       "spec": {"hard": {"requests." + resource: str(int(raw))}}})
    if allocated > len(profiles):
        raise ValueError("tenant limits exceed detected inventory")
    if any(len(obj["metadata"]["name"]) > 253 for obj in quotas):
        raise ValueError("quota name too long")
    return {"apiVersion": "v1", "kind": "List", "items": profiles + quotas}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("provider", "kind", "resource"):
        parser.add_argument("--" + key, required=True)
    parser.add_argument("--tenant", action="append", default=[], metavar="NAMESPACE=COUNT")
    args = parser.parse_args()
    try:
        provider = registry.load("airm.accelerator_providers", args.provider)
        result = export(provider, args.kind, args.resource, args.tenant)
    except NoHardware as err:
        parser.exit(3, f"SKIP: {err}\n")
    except (ValueError, KeyError, AssertionError) as err:
        parser.error(str(err))
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
