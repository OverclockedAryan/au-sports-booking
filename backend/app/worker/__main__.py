"""Entrypoint for ``python -m app.worker``: the outbox loop (#74); daily jobs follow in #78."""

from app.worker.runner import main

if __name__ == "__main__":
    main()
