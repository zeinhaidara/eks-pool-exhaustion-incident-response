#!/usr/bin/env python3
"""Unattended end-to-end scenario.

Gates (these fail the run): baseline healthy, the bad release breaks ingest only, rollback recovers,
v2.5.1 survives the same fault, and the happy-path smoke test passes v2.5.0 while fault injection fails it.
Everything else is evidence: printed as NOTE and written to evidence/, never asserted."""
import json
import os
import subprocess
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tools"))
import simlib  # noqa: E402

os.chdir(os.path.join(os.path.dirname(__file__), ".."))
EVIDENCE = os.environ.get("EVIDENCE_DIR", ".run/evidence")
os.makedirs(EVIDENCE, exist_ok=True)
INGEST, OTHERS = "/api/v1/ingest", ("/api/v1/status", "/api/v1/items")
FAILS, OBSERVATIONS = [], []


def run(cmd, check=True, env=None):
    print(f"\n$ {cmd}", flush=True)
    r = subprocess.run(cmd, shell=True, env={**os.environ, **(env or {})}, check=False)
    if check and r.returncode:
        sys.exit(f"command failed: {cmd}")
    return r.returncode


def gate(label, ok, detail=""):
    print(f"{'PASS' if ok else 'FAIL'}  {label} {detail}", flush=True)
    if not ok:
        FAILS.append(f"{label} {detail}")


def note(label, detail):
    """Evidence only: recorded, never asserted."""
    print(f"NOTE  {label}: {detail}", flush=True)
    OBSERVATIONS.append(f"- {label}: {detail}")


def eventually(label, check, tries=8, pause=3, window=10):
    detail = ""
    for _ in range(tries):
        time.sleep(pause)
        ok, detail = check(simlib.gateway_window(window))
        if ok:
            return gate(label, True, detail)
    gate(label, False, detail)


def others_ok(s):
    return all(r in s and s[r]["rate"] < 0.01 and s[r]["n"] > 10 for r in OTHERS)


def healthy(s):
    i = s.get(INGEST)
    return bool(i) and i["n"] > 50 and i["rate"] < 0.02 and others_ok(s), \
        f"ingest 5xx={i and round(i['rate'] * 100, 1)}% others_ok={others_ok(s)}"


def broken(s):
    i = s.get(INGEST)
    return bool(i) and i["rate"] >= 0.15 and others_ok(s), \
        f"ingest 5xx={i and round(i['rate'] * 100, 1)}% (>=15% expected) others_ok={others_ok(s)}"


def canary(cmd, version, *extra):
    """Run scripts/canary.sh; return (passed, report)."""
    line = f"./scripts/canary.sh {cmd} {version} {' '.join(map(str, extra))}"
    print(f"\n$ {line}", flush=True)
    r = subprocess.run(line, shell=True, capture_output=True, text=True, check=False)
    print("\n".join(ln for ln in r.stdout.splitlines() if ln.startswith(("REPORT", cmd))), flush=True)
    rep = next((json.loads(ln[7:]) for ln in r.stdout.splitlines() if ln.startswith("REPORT ")), {})
    return r.returncode == 0, rep


def write_evidence(rows, rep_fill, rep_short, rep_long, ordering):
    ts = float(simlib.state().get("TIME_SCALE", 10))
    with open(f"{EVIDENCE}/prevention.md", "w") as f:
        f.write(f"# Pre-release checks vs the regression\n\nTIME_SCALE={ts:g}; windows are production seconds. "
                "Gate: errors<=5%, p95<=half the gateway timeout, pool saturation<=0.8, no waiters.\n\n"
                "| check | version | verdict | errors | p95 ms (real) | max pool active/max | max waiters |\n"
                "|---|---|---|---|---|---|---|\n")
        f.writelines(f"| {name} | {version} | {'PASS' if ok else 'FAIL'} | {r.get('error_rate')} | {r.get('p95_ms')} "
                     f"| {r.get('saturation')} | {r.get('max_waiting')} |\n" for name, version, ok, r in rows)
        f.write("\nThe smoke test passes v2.5.0 because with a healthy external API no retry ever runs: the connection "
                "is held for ~20 ms. Only a fault (slow or flaky external API) exposes it.\n")
    with open(f"{EVIDENCE}/pool-fill.md", "w") as f:
        f.write("# Measured pool-fill time (v2.5.0, one replica, cold pool, external API flaky 60%)\n\n"
                f"- The pool reached active=max after {rep_fill.get('fill_s')} production s "
                f"({round((rep_fill.get('fill_s') or 0) / ts, 1)} real s at TIME_SCALE={ts:g}).\n"
                f"- A {rep_short.get('window_s')} s canary window saw saturation {rep_short.get('saturation')}; "
                f"a {rep_long.get('window_s')} s window saw saturation {rep_long.get('saturation')}, "
                f"{rep_long.get('max_waiting')} waiters and p95 {rep_long.get('p95_ms')} ms.\n"
                "- Numbers vary run to run and are not asserted.\n")
    with open(f"{EVIDENCE}/orderings.md", "w") as f:
        f.write("# Acquire timeout vs gateway timeout (v2.5.0 under the fault)\n\n"
                "| ordering | gateway status counts | pool errors in ingest logs | median ingest error request_ms |\n"
                "|---|---|---|---|\n"
                + "".join(f"| {name} | {st} | {err['count']} | {err['median_request_ms']} |\n"
                          for name, st, err in ordering)
                + f"\nGateway timeout = {simlib.gateway_timeout_real_ms():.0f} ms real. In app-first the pool gives up just "
                  "before the gateway; in gateway-first just after, so the gateway answers 504 first and the app's "
                  "errors arrive later. These numbers are observations, not assertions.\n")
    with open(f"{EVIDENCE}/observations.md", "w") as f:
        f.write("# Observations from the last scenario run (not asserted)\n\n" + "\n".join(OBSERVATIONS) + "\n")


def main():
    run("make down", check=False)
    run("make baseline")
    gw_ms = simlib.gateway_timeout_real_ms()
    eventually("baseline healthy", healthy)

    run("make deploy-bad")
    time.sleep(15)
    eventually("v2.5.0 breaks ingest only", broken, tries=10)
    i = simlib.gateway_window(10).get(INGEST, {})
    note("failed requests take", f"median {i.get('failed_median_ms')} ms (gateway timeout {gw_ms:.0f} ms)")
    states = simlib.db_states()
    note("DB connections", f"{sum(states.values())}/{simlib.MAX_CONNECTIONS} {states}")
    note("max pool waiters", max(p["pool"]["waiting"] for p in simlib.pool_metrics()))
    note("DB CPU", f"{simlib.db_cpu_percent()}%")
    run("make triage", env={"EVIDENCE_DIR": f"{EVIDENCE}/triage", "TRIAGE_SINCE": "20s"})

    ordering = [("app-first", simlib.gateway_window(30)[INGEST]["status"], simlib.ingest_errors(30))]
    run("scripts/sim.sh deploy v2.5.0", env={"ORDERING": "gateway-first"})
    time.sleep(15)
    ordering.append(("gateway-first", simlib.gateway_window(20)[INGEST]["status"], simlib.ingest_errors(20)))
    for name, st, err in ordering:
        note(f"ordering {name}", f"gateway {st}, app pool errors {err}")
    run("scripts/sim.sh deploy v2.5.0", env={"ORDERING": "app-first"})

    run("make rollback")
    time.sleep(8)
    eventually("rollback recovers", healthy, tries=10)
    run("make verify", check=False)

    run("scripts/sim.sh deploy v2.5.1")
    time.sleep(8)
    eventually("v2.5.1 survives the same fault", healthy, tries=10)

    rows = []
    for version in ("v2.5.0", "v2.4.1", "v2.5.1"):
        ok, rep = canary("smoke", version)
        rows.append(("smoke, healthy external API", version, ok, rep))
        if version == "v2.5.0":
            gate("smoke test (healthy external API) passes v2.5.0", ok, str(rep.get("status")))
    for version in ("v2.5.0", "v2.4.1", "v2.5.1"):
        ok, rep = canary("fault-test", version)
        rows.append(("fault injection, slow external API", version, ok, rep))
        if version == "v2.5.0":
            gate("fault injection fails v2.5.0", not ok, f"errors={rep.get('error_rate')} p95={rep.get('p95_ms')}")
        else:
            note(f"fault injection {version}", "PASS" if ok else "FAIL")

    _, rep_fill = canary("canary", "v2.5.0", 240)
    fill = rep_fill.get("fill_s") or 60
    short, long_ = max(5, round(0.4 * fill)), min(240, max(60, round(2.5 * fill)))
    ok_s, rep_short = canary("canary", "v2.5.0", short)
    ok_l, rep_long = canary("canary", "v2.5.0", long_)
    rows += [(f"canary window {short}s (< fill {fill}s)", "v2.5.0", ok_s, rep_short),
             (f"canary window {long_}s (> fill {fill}s)", "v2.5.0", ok_l, rep_long)]
    note("canary window shorter than pool fill", "passes v2.5.0" if ok_s else "fails v2.5.0")
    note("canary window longer than pool fill", "passes v2.5.0" if ok_l else "fails v2.5.0")
    write_evidence(rows, rep_fill, rep_short, rep_long, ordering)

    if not os.environ.get("KEEP_STACK"):
        run("make down", check=False)
    if FAILS:
        print("\nFAILED:\n  " + "\n  ".join(FAILS))
        sys.exit(1)
    print("\nALL SCENARIO CHECKS PASSED")


if __name__ == "__main__":
    main()
