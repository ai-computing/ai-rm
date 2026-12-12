"""Render offline snapshots and matched rm-bench runs without a web server."""
import argparse
from html import escape
import json
import math
from pathlib import Path

METRICS = {"tok_s": "Throughput · tok/s", "ttft_p90_ms": "TTFT p90 · ms",
           "tpot_p90_ms": "TPOT p90 · ms", "slo_attainment_pct": "SLO attained · %"}
KEYS = ("model", "workload", "kv_transport", "run_id")


def sample(rows):
    values, key = {}, None
    for row in rows:
        name = row["name"]
        if name not in METRICS:
            continue
        tags = row["tags"]
        identity = tuple(tags[k] for k in KEYS)
        if not all(isinstance(v, str) and v.strip() for v in identity) or (key and key != identity):
            raise ValueError("mixed or missing run identity")
        key = identity
        value = row["value"]
        if (name in values or type(value) not in (float, int) or not math.isfinite(value)
                or value < 0 or (name == "slo_attainment_pct" and value > 100)):
            raise ValueError("duplicate or invalid metric: " + name)
        values[name] = value
    if set(values) != set(METRICS):
        raise ValueError("incomplete rm-bench sample")
    return key, values


def report(before=None, after=None, locality=None, start=None):
    result = {"schema": "ai-rm/report/v1"}
    if before is not None or after is not None:
        a, left = sample(before)
        b, right = sample(after)
        if a[:-1] != b[:-1] or a[-1] == b[-1]:
            raise ValueError("need distinct runs with matching model, workload and KV transport")
        result["benchmark"] = dict(zip(KEYS[:-1], a[:-1]), runs=[a[-1], b[-1]],
                                   source="simulation" if a[0].startswith("sim-") else "unverified")
        result["metrics"] = {k: {"before": left[k], "after": right[k], "delta": right[k] - left[k]}
                             for k in METRICS}
    if locality is not None:
        if locality["schema"] != "ai-rm/locality/v1":
            raise ValueError("unsupported locality schema")
        result["locality"] = {k: locality[k] for k in ("model", "pool", "target", "baseline_node",
                                                       "suggested_node", "action", "nodes")}
    if start is not None:
        result["start"] = {k: start[k] for k in ("node", "action", "units", "watts", "millicents_hour")}
        if "rollout" in start:
            outcome, rollback = start["rollout"], start["rollback"]
            if (outcome not in ("available", "deadline_exceeded", "timeout", "ownership_lost")
                    or rollback not in ("none", "patch_accepted")
                    or (rollback == "patch_accepted" and outcome != "deadline_exceeded")
                    or start["action"] != "patched" or type(start["generation"]) is not int
                    or start["generation"] < 1):
                raise ValueError("inconsistent rollout evidence")
            result["start"].update(rollout=outcome, rollback=rollback, generation=start["generation"])
        elif "rollback" in start or "generation" in start:
            raise ValueError("missing rollout outcome")
    if len(result) == 1:
        raise ValueError("provide at least one input")
    return result


def html(data):
    def e(value):
        return escape(str(value)) if value is not None else "—"

    def details(items):
        return "<dl>" + "".join(f"<div><dt>{e(k)}</dt><dd>{e(v)}</dd></div>"
                                 for k, v in items.items()) + "</dl>"

    parts = ["""<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<title>AI-RM · Integration report</title>
<style>
body{font:16px/1.55 system-ui;margin:auto;max-width:970px;padding:4vw;background:#f1f5f8;color:#163145}
header{border-top:5px solid #00786d;padding-top:18px}small,dt{color:#3f626e}h1,h2{margin:0 0 10px}
section{background:white;border:1px solid #d5e0e6;border-radius:14px;padding:3%;margin-top:20px}
dl{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,190px),1fr));gap:14px}
dd{margin:0;font-weight:600}dd,td,th,p{overflow-wrap:anywhere}
table{width:100%;border-collapse:collapse;font-variant-numeric:tabular-nums}
td,th{padding:10px 3px;text-align:right;border-bottom:1px solid #d5e0e6}
th:first-child{text-align:left}b{color:#006b61}meter{display:block;margin-left:auto;width:90%;height:9px}
</style><header><small>AI-RM &nbsp; / &nbsp; OFFLINE REPORT &nbsp; / &nbsp; V1</small>
<h1>Placement &amp; performance</h1>Independent snapshots. No shared run or causal link is assumed.</header>"""]
    if "locality" in data:
        obj = data["locality"]
        parts += ["<section><h2>01 · Cache locality</h2>",
                  details({k: v for k, v in obj.items() if k != "nodes"}),
                  "<h3>Node observations</h3>", details(obj["nodes"]), "</section>"]
    if "start" in data:
        start = data["start"]
        message = {
            "available": "Deployment available · inference unverified",
            "deadline_exceeded": "Rollout failed · progress deadline exceeded",
            "timeout": "Observation timed out · check Deployment",
            "ownership_lost": "Deployment changed · check current revision",
        }.get(start.get("rollout"), "Rollout unverified")
        if start.get("rollback") == "patch_accepted":
            message += " · rollback requested, scale-down unverified"
        parts += ["<section><h2>02 · Start gate</h2><strong>", message, "</strong>", details(start),
                  "<small>Power and cost are estimates.</small></section>"]
    if "benchmark" in data:
        meta = data["benchmark"]
        parts += ["<section><h2>03 · Matched benchmark</h2><b>", e(meta["source"]).upper(),
                  "</b>", details({k: v for k, v in meta.items() if k not in ("runs", "source")}),
                  "<table><tr><th>Metric</th><th>A</th><th>B</th><th>B − A</th></tr>"]
        for key, label in METRICS.items():
            row = data["metrics"][key]
            high = max(row["before"], row["after"]) or 1
            parts.append(f"<tr><th>{label}</th>")
            for v in [row["before"], row["after"]]:
                parts.append(f'<td>{v:.2f}<meter min="0" max="{high}" value="{v}"></meter></td>')
            parts.append(f'<td>{row["delta"]:+.2f}</td></tr>')
        parts += ["</table><p>Lower latency and higher throughput or SLO attainment are preferable. "
                  "Each row has its own scale. SLO differences are percentage points.</p>",
                  details(dict(zip(("A", "B"), meta["runs"]))), "</section>"]
    return "".join(parts) + "</html>"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("before", "after", "locality", "start"):
        parser.add_argument("--" + name, type=Path)
    parser.add_argument("--out", type=Path, required=True, help="new HTML file (JSON goes to stdout)")
    args = vars(parser.parse_args())
    dest = args.pop("out")
    try:
        data = report(**{k: json.loads(v.read_text(encoding="utf-8")) for k, v in args.items() if v})
        output = html(data)
        with dest.open("x", encoding="utf-8") as stream:
            stream.write(output)
        print(json.dumps(data, indent=2, allow_nan=False))
    except (ValueError, TypeError, KeyError, AttributeError, OverflowError, OSError) as err:
        parser.error(str(err))


if __name__ == "__main__":
    main()
