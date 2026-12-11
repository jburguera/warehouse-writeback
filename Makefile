PYTHON ?= python3
VENV := .venv
PY := $(VENV)/bin/python
DB := build/writeback.duckdb
WB := $(PY) -m writeback --db $(DB)

.PHONY: setup data test demo results all clean

# Create the virtual environment with the pinned versions.
setup:
	$(PYTHON) -m venv $(VENV)
	$(VENV)/bin/python -m pip install --upgrade pip
	$(VENV)/bin/python -m pip install -r requirements.txt

# Regenerate the synthetic data/ files (seed 20261203).
data:
	$(PY) -m generator --out data

test:
	$(PY) -m pytest -q

# The whole story on a fresh database: first diff, dry run, real run,
# export of the live state, second diff, second run, audit check, report.
demo:
	rm -rf build
	@echo "== 1. diff: golden record vs yesterday's export"
	$(WB) diff
	@echo "== 2. dry run: read and check only"
	$(WB) run --dry-run
	@echo "== 3. real run"
	$(WB) run
	@echo "== 4. export today's live state"
	$(WB) export-live --out build/exports
	@echo "== 5. second diff, against today's live state"
	$(WB) diff --exports build/exports
	@echo "== 6. second run: nothing new to send"
	$(WB) run
	@echo "== 7. audit chain"
	$(WB) verify-audit
	@echo "== 8. report"
	$(WB) report

# docs/results.md (and the figures in both READMEs) from the database.
results:
	$(PY) -m scripts.write_results --db $(DB)

all:
	$(MAKE) data
	$(MAKE) test
	$(MAKE) demo
	$(MAKE) results

# Remove generated files (the working database lives in build/).
clean:
	rm -rf build .pytest_cache
	find . -path ./.venv -prune -o -name __pycache__ -type d -prune -exec rm -rf {} +
