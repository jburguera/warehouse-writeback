PYTHON ?= python3
VENV := .venv
PY := $(VENV)/bin/python

.PHONY: setup data test clean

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

# Remove generated files (the working database lives in build/).
clean:
	rm -rf build .pytest_cache
	find . -path ./.venv -prune -o -name __pycache__ -type d -prune -exec rm -rf {} +
