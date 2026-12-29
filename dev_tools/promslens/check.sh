#!/bin/bash
set -e
uv run ruff check
uv run bandit -c pyproject.toml -r promslens/ app.py tests/
uv run mypy --ignore-missing-imports promslens/ app.py
uv run python -m unittest discover tests
