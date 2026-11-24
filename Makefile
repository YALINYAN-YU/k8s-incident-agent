PY ?= python

.PHONY: gen test lint

gen:
	$(PY) -m incident_agent gen --out data/synthetic

test:
	$(PY) -m pytest -q

lint:
	$(PY) -m ruff check src tests
