"""Self-update system for Relay.

Everything in this package uses ONLY the Python standard library, so the supervisor
(scripts/run_server.py) can apply an update before - or without - the backend's own
dependencies being importable, and so a broken dependency set can never stop a rollback.

Flow (see README, section "Updates"):
    developer -> upload.bat -> branch `dev` -> GitHub Actions -> branch `release` (+ update-manifest.json)
    user app  -> check (GitHub API) -> fetch `release` into refs/relay/update -> verify (SHA + manifest)
              -> pending.json -> server exits (code 75) -> supervisor: backup -> apply -> health check
              -> success: what's-new dialog   |   failure: automatic rollback of code + configuration
"""
from .version import read_version  # noqa: F401
