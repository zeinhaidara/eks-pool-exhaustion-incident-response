#!/usr/bin/env bash
# Upstream fault control without publishing its port: no argument = GET /control, JSON argument = POST it.
cd "$(dirname "$0")/.." || exit 1
docker compose exec -T upstream python -c '
import sys, urllib.request
body = sys.argv[1].encode() if len(sys.argv) > 1 else None
print(urllib.request.urlopen(urllib.request.Request("http://localhost:8080/control", data=body)).read().decode())' "$@"
