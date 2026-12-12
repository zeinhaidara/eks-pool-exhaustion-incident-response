# Incident simulation. Fast mode by default: TIME_SCALE=10 runs the 30 s gateway timeout as 3 s.
#   make test                  full unattended scenario
#   make demo                  narrated walkthrough (DEMO_PAUSE=1 to step with Enter)
#   make baseline / deploy-bad / triage / rollback / verify / canary / down
#   ORDERING=gateway-first make deploy-bad   pool gives up after the gateway instead of before (default: app-first)
SIM := ./scripts/sim.sh

.PHONY: demo baseline deploy-bad triage rollback verify canary fault-test smoke evidence test down diff live
demo:
	./scripts/demo.sh

baseline:
	$(SIM) up
	$(SIM) fault flaky 0.05
	@sleep 8; python3 tools/simlib.py healthy 0

deploy-bad:
	$(SIM) deploy v2.5.0
	$(SIM) fault flaky 0.6
	@echo "v2.5.0 live; upstream now times out on 60% of calls. Wait ~15 s, then: make triage"

triage:
	./scripts/triage.sh

rollback:
	$(SIM) deploy v2.4.1

verify:
	python3 tools/simlib.py healthy 15

# Pre-release checks on one extra replica. CANARY_VERSION=v2.5.0 CANARY_WINDOW=120 make canary
CANARY_VERSION ?= v2.5.1
CANARY_WINDOW ?= 120
canary:
	./scripts/canary.sh canary $(CANARY_VERSION) $(CANARY_WINDOW)

fault-test:
	./scripts/canary.sh fault-test $(CANARY_VERSION)

smoke:
	./scripts/canary.sh smoke $(CANARY_VERSION)

evidence:
	EVIDENCE_DIR=evidence python3 tests/scenario.py

test:
	python3 tests/scenario.py

live:
	@echo "Live view: http://127.0.0.1:$${LIVE_PORT:-8090}  (start with make baseline; optional, nothing depends on it)"

diff:
	diff -u sim/versions/v2_4_1.py sim/versions/v2_5_0.py || true

down:
	$(SIM) down
