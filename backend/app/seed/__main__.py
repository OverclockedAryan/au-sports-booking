"""Entrypoint for ``python -m app.seed [--dev]`` (see ``app/seed/cli.py``)."""

from app.seed.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
