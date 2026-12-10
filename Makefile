PYTHON ?= python3
VENV := .venv

.PHONY: setup clean

# Create the virtual environment with the pinned versions.
setup:
	$(PYTHON) -m venv $(VENV)
	$(VENV)/bin/python -m pip install --upgrade pip
	$(VENV)/bin/python -m pip install -r requirements.txt

# Remove generated files (the working database lives in build/).
clean:
	rm -rf build .pytest_cache
	find . -path ./.venv -prune -o -name __pycache__ -type d -prune -exec rm -rf {} +
