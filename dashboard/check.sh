#!/bin/bash
set -e
uv run ruff check .
uv run bandit -c pyproject.toml -r dashboard/ tests/ --severity-level medium
uv audit --locked --ignore GHSA-5239-wwwm-4pmq
uv run mypy --ignore-missing-imports dashboard/ tests/
uv run pytest
