"""Helpers shared by the Makefile, triage script and scenario test."""
import json
import subprocess
import sys
import time

sys.path.insert(0, __import__("os").path.dirname(__file__))
import logstats  # noqa: E402

MAX_CONNECTIONS = 200


def sh(cmd, check=True):
    return subprocess.run(cmd, shell=True, capture_output=True, text=True, check=check).stdout


def window_logs(service, seconds):
    return list(logstats.events(sh(f"docker compose logs --no-log-prefix --since {int(seconds)}s {service}").splitlines()))


def gateway_window(seconds):
    return logstats.gateway_summary(window_logs("gateway", seconds))


def db_states():
    out = sh('docker compose exec -T postgres psql -U sim -d sim -At -F, -c '
             '"select coalesce(state,\'none\'), count(*) from pg_stat_activity where datname=\'sim\' group by 1"')
    return {k: int(v) for k, v in (row.split(",") for row in out.splitlines() if row)}


def pool_metrics(replicas=4):
    py = "import urllib.request;print(urllib.request.urlopen('http://localhost:8080/metrics').read().decode())"
    out = []
    for i in range(1, replicas + 1):
        try:
            out.append(json.loads(sh(f'docker compose exec -T --index {i} ingest python -c "{py}"')))
        except Exception:  # noqa: BLE001
            pass
    return out


def db_cpu_percent():
    out = sh("docker stats --no-stream --format '{{.CPUPerc}}' $(docker compose ps -q postgres)").strip()
    return float(out.rstrip("%") or 0)


def describe(summary):
    return {r: {"n": s["n"], "5xx%": round(s["rate"] * 100, 1), "status": s["status"], "p95_ms": round(s["p95_ms"])}
            for r, s in summary.items()}


def healthy_check(seconds=10):
    """Used by `make verify`: exit non-zero unless service looks healthy."""
    s = gateway_window(seconds)
    ingest = s.get("/api/v1/ingest")
    pools = pool_metrics()
    waiting = max((p["pool"]["waiting"] for p in pools), default=0)
    print(json.dumps(describe(s), indent=1))
    print("pool:", [p["pool"] for p in pools], "db:", db_states())
    ok = bool(ingest) and ingest["rate"] < 0.02 and all(v["rate"] < 0.01 for r, v in s.items() if r != "/api/v1/ingest")
    ok = ok and waiting == 0
    print("VERIFY:", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    if sys.argv[1] == "healthy":
        time.sleep(float(sys.argv[2]) if len(sys.argv) > 2 else 0)
        sys.exit(healthy_check())


def state():
    out = {}
    try:
        for line in open(".run/state.env"):
            k, _, v = line.strip().partition("=")
            out[k] = v
    except OSError:
        pass
    return out


def gateway_timeout_real_ms():
    return 30 * 1000 / float(state().get("TIME_SCALE", 10))


def ingest_errors(seconds):
    errs = logstats.pool_errors(window_logs("ingest", seconds))
    return {"count": len(errs), "median_request_ms": logstats.pct([e["request_ms"] for e in errs], 0.5)}
