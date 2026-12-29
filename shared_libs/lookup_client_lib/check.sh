#!/bin/bash
set -e
uv run ruff check
uv run bandit -c pyproject.toml -r lookup_client_lib/ tests/
uv run mypy --ignore-missing-imports lookup_client_lib/
uv run python -m unittest discover -s tests -p "test_*.py"
