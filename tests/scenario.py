#!/usr/bin/env python3
"""Unattended end-to-end scenario. Asserts bands, never exact timings; each check polls a few windows."""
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
NOTES = {}
INGEST, OTHERS = "/api/v1/ingest", ("/api/v1/status", "/api/v1/items")
FAILS = []


def run(cmd, check=True, env=None):
    print(f"\n$ {cmd}", flush=True)
    r = subprocess.run(cmd, shell=True, env={**os.environ, **(env or {})})
    if check and r.returncode:
        sys.exit(f"command failed: {cmd}")
    return r.returncode


def eventually(label, check, tries=8, pause=3, window=10):
    """check(summary) -> (ok, detail). Passes as soon as one window passes."""
    detail = ""
    for _ in range(tries):
        time.sleep(pause)
        summary = simlib.gateway_window(window)
        ok, detail = check(summary)
        if ok:
            print(f"PASS  {label}: {detail}", flush=True)
            return
    FAILS.append(f"{label}: {detail}")
    print(f"FAIL  {label}: {detail}", flush=True)


def others_ok(s):
    return all(r in s and s[r]["rate"] < 0.01 and s[r]["n"] > 10 for r in OTHERS)


def healthy(s):
    i = s.get(INGEST)
    ok = bool(i) and i["n"] > 50 and i["rate"] < 0.02 and others_ok(s)
    return ok, f"ingest 5xx={i and round(i['rate']*100,1)}% n={i and i['n']} others_ok={others_ok(s)}"


def broken(s):
    i = s.get(INGEST)
    ok = bool(i) and i["rate"] >= 0.15 and others_ok(s)
    return ok, f"ingest 5xx={i and round(i['rate']*100,1)}% (lower bound 15%) others_ok={others_ok(s)}"


def canary(cmd, version, *extra):
    """Run scripts/canary.sh, return (passed, report dict)."""
    line = f"./scripts/canary.sh {cmd} {version} {' '.join(map(str, extra))}"
    print(f"\n$ {line}", flush=True)
    r = subprocess.run(line, shell=True, capture_output=True, text=True)
    print("\n".join(ln for ln in r.stdout.splitlines() if ln.startswith(("REPORT", cmd))), flush=True)
    rep = next((json.loads(ln[7:]) for ln in r.stdout.splitlines() if ln.startswith("REPORT ")), {})
    return r.returncode == 0, rep


def expect(label, cond, detail=""):
    print(("PASS  " if cond else "FAIL  ") + f"{label} {detail}", flush=True)
    if not cond:
        FAILS.append(f"{label} {detail}")


def write_prevention(rows, fill, rep_short, rep_long, rep_fill):
    ts = float(simlib.state().get("TIME_SCALE", 10))
    with open(f"{EVIDENCE}/prevention.md", "w") as f:
        f.write(f"# Pre-release checks vs the regression\n\nTIME_SCALE={ts:g}; seconds below are production seconds "
                f"(real seconds x {ts:g}). Gate: errors<=5%, p95<=15 s equivalent, pool saturation<=0.8, no waiters.\n\n"
                "| check | version | window | verdict | errors | p95 ms (real) | max pool active/max | max waiters |\n"
                "|---|---|---|---|---|---|---|---|\n")
        for name, version, window, ok, r in rows:
            f.write(f"| {name} | {version} | {window} | {'PASS' if ok else 'FAIL'} | {r.get('error_rate')} | {r.get('p95_ms')} "
                    f"| {r.get('saturation')} | {r.get('max_waiting')} |\n")
        f.write("\nThe smoke test passes v2.5.0 because with a healthy upstream no retry ever runs: "
                "the connection is held for ~20 ms. Only a fault (slow or flaky upstream) exposes it.\n")
    with open(f"{EVIDENCE}/pool-fill.md", "w") as f:
        f.write("# Measured pool-fill time (v2.5.0, one replica, cold pool, upstream flaky 60%)\n\n"
                f"- Pool reached active=max after **{rep_fill.get('fill_s')} production s** "
                f"({round((rep_fill.get('fill_s') or 0) / ts, 1)} real s at TIME_SCALE={ts:g}).\n"
                f"- First client-visible error: {rep_fill.get('first_error_s')} production s "
                "(fill time + pool acquire timeout, if the load keeps the pool saturated).\n"
                f"- A canary window of {rep_short.get('window_s')} s saw saturation {rep_short.get('saturation')} and passed; "
                f"a window of {rep_long.get('window_s')} s saw saturation {rep_long.get('saturation')}, "
                f"{rep_long.get('max_waiting')} waiters, p95 {rep_long.get('p95_ms')} ms and failed.\n"
                "- Numbers vary run to run; tests assert bands only. The fill time depends on load per replica "
                "relative to pool capacity.\n")


def main():
    run("make down", check=False)
    gw_ms = None

    run("make baseline")
    gw_ms = simlib.gateway_timeout_real_ms()
    eventually("baseline healthy", healthy)

    # ---- bad deploy: ingest breaks, other routes stay healthy
    run("make deploy-bad")
    time.sleep(15)
    eventually("v2.5.0 breaks ingest only", broken, tries=10)
    s = simlib.gateway_window(10)
    i = s.get(INGEST, {})
    expect("failed requests take ~gateway timeout", 0.85 * gw_ms <= i.get("failed_median_ms", 0) <= 1.1 * gw_ms,
           f"median={i.get('failed_median_ms')}ms gateway={gw_ms:.0f}ms")
    states = simlib.db_states()
    total = sum(states.values())
    expect("DB connections below max", total < simlib.MAX_CONNECTIONS, f"{total}/{simlib.MAX_CONNECTIONS} {states}")
    expect("connections pinned idle-in-transaction", states.get("idle in transaction", 0) >= 40, str(states))
    waiting = max(p["pool"]["waiting"] for p in simlib.pool_metrics())
    expect("pool waiting > 0", waiting > 0, f"max waiting={waiting}")
    cpu = simlib.db_cpu_percent()
    expect("DB CPU low", cpu < 25, f"{cpu}%")
    run("make triage", env={"EVIDENCE_DIR": f"{EVIDENCE}/triage", "TRIAGE_SINCE": "20s"})
    # ---- ordering. A fully slow external API (rate 1.0) gives pool pressure no matter how fast the machine is,
    # so these checks do not depend on the 60% flaky load level.
    run("scripts/sim.sh fault slow 1.0")
    time.sleep(10)
    app_first, app_errs = {}, {"count": 0, "median_request_ms": 0.0}
    for _ in range(8):
        app_first, app_errs = simlib.gateway_window(20)[INGEST]["status"], simlib.ingest_errors(20)
        if app_errs["count"]:
            break
        time.sleep(5)
    # pool gives up AFTER the gateway -> gateway answers 504, pool errors arrive orphaned
    run("scripts/sim.sh deploy v2.5.0", env={"ORDERING": "gateway-first"})
    time.sleep(15)
    st, err = {}, {"count": 0, "median_request_ms": 0.0}
    for _ in range(8):   # observe until both signals are visible; predicates below are unchanged
        st, err = simlib.gateway_window(20)[INGEST]["status"], simlib.ingest_errors(20)
        if sum(n for c, n in st.items() if c >= 500) and err["count"]:
            break
        time.sleep(5)
    five = sum(n for c, n in st.items() if c >= 500)
    expect("gateway-first: failures are 504s", five > 0 and st.get(500, 0) <= 0.05 * five, str(st))
    expect("app-first: the app logs its own pool-timeout errors before the gateway gives up",
           app_errs["count"] > 0 and 0 < app_errs["median_request_ms"] < gw_ms, str(app_errs))
    expect("gateway-first: pool errors arrive after gateway gave up", err["median_request_ms"] > gw_ms, str(err))
    with open(f"{EVIDENCE}/orderings.md", "w") as f:
        f.write("# Acquire timeout vs gateway timeout (v2.5.0 under the fault)\n\n"
                f"Gateway timeout = {gw_ms:.0f} ms real (30 s at TIME_SCALE).\n\n"
                "| ordering | acquire timeout | gateway status counts | pool errors in ingest logs "
                "| median ingest error request_ms |\n"
                "|---|---|---|---|---|\n"
                f"| app-first | just below gateway | {app_first} | {app_errs['count']} "
                f"| {app_errs['median_request_ms']} (before the gateway gives up) |\n"
                f"| gateway-first | just above gateway | {st} | {err['count']} "
                f"| {err['median_request_ms']} (after the gateway gave up) |\n\n"
                "app-first matches a ~30 s failure that the gateway logs as the backend's own 500. "
                "gateway-first yields 504s and the app's errors arrive orphaned.\n")
    run("scripts/sim.sh deploy v2.5.0", env={"ORDERING": "app-first"})
    run("scripts/sim.sh fault flaky 0.6")   # back to the incident condition

    # ---- rollback recovers (upstream fault is still active)
    run("make rollback")
    time.sleep(8)
    eventually("rollback recovers", healthy, tries=10)
    run("make verify")

    # ---- v2.5.1 survives the same fault
    run("scripts/sim.sh deploy v2.5.1")
    up = json.loads(subprocess.check_output("curl -s http://127.0.0.1:8081/control", shell=True))
    expect("fault still active", up["rate"] == 0.6, str(up))
    time.sleep(8)
    eventually("v2.5.1 survives the fault", healthy, tries=10)

    # ---- prevention: what would have caught it?
    rows = []
    for version, want_pass in (("v2.5.0", True), ("v2.4.1", True), ("v2.5.1", True)):
        ok, rep = canary("smoke", version)
        rows.append(("smoke, healthy upstream", version, "-", ok, rep))
        expect(f"smoke test (healthy upstream) passes {version}", ok == want_pass, str(rep.get("status")))
    for version, want_pass in (("v2.5.0", False), ("v2.4.1", True), ("v2.5.1", True)):
        ok, rep = canary("fault-test", version)
        rows.append(("fault injection, slow upstream", version, 120, ok, rep))
        expect(f"fault injection {'passes' if want_pass else 'fails'} {version}", ok == want_pass,
               f"err={rep.get('error_rate')} p95={rep.get('p95_ms')} "
               f"sat={rep.get('saturation')} waiting={rep.get('max_waiting')}")

    # canary under the production fault (upstream flaky 60%): window vs pool-fill time
    ok, rep = canary("canary", "v2.5.0", 240)
    fill = rep.get("fill_s")
    expect("pool fills under the fault (measured)", fill is not None,
           f"fill={fill} production s, first_error={rep.get('first_error_s')}")
    fill = fill or 60
    gate_s = rep.get("gate_s") or fill   # when saturation first exceeds the gate's 80%
    NOTES["fill"] = (fill, rep)
    short, long_ = max(5, round(0.4 * gate_s)), min(240, max(60, round(2.5 * fill)))
    for _ in range(3):   # the pool fills at a random pace; a false pass needs one run slower than the measured one
        ok, rep_s = canary("canary", "v2.5.0", short)
        if ok:
            break
    rows.append((f"canary window {short}s (< saturation gate {gate_s}s)", "v2.5.0", short, ok, rep_s))
    expect(f"canary window {short}s < pool-fill time FALSELY passes v2.5.0", ok, str(rep_s.get("saturation")))
    ok, rep_l = canary("canary", "v2.5.0", long_)
    rows.append((f"canary window {long_}s (> fill {fill}s)", "v2.5.0", long_, ok, rep_l))
    expect(f"canary window {long_}s > fill time fails v2.5.0", not ok,
           f"sat={rep_l.get('saturation')} waiting={rep_l.get('max_waiting')} p95={rep_l.get('p95_ms')}")
    for version in ("v2.4.1", "v2.5.1"):
        ok, rep_v = canary("canary", version, long_)
        rows.append((f"canary window {long_}s", version, long_, ok, rep_v))
        expect(f"canary window {long_}s passes {version}", ok)
    write_prevention(rows, fill, rep_s, rep_l, rep)

    if not os.environ.get("KEEP_STACK"):   # CI keeps the stack up to collect logs, then tears down
        run("make down", check=False)
    if FAILS:
        print("\nFAILED:\n  " + "\n  ".join(FAILS))
        sys.exit(1)
    print("\nALL SCENARIO CHECKS PASSED")


if __name__ == "__main__":
    main()
