"""Entry point for PromsLens (run via `uv run python app.py` or packaged with PyInstaller)."""
from __future__ import annotations

from promslens.ui.main_window import run_app

if __name__ == "__main__":
    run_app()
