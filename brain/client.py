"""One place that opens a TypeDB 3.x connection for the LOOPER brain.

TypeDB 3 needs a login on every edition, and the driver must match the server's
minor version (a 3.12 driver cannot talk to a 3.11 server). See README.md.

Environment:
    TYPEDB_ADDRESS   host:port (default localhost:1729)
    TYPEDB_DB        database name (default localloop)
    TYPEDB_USERNAME  default admin
    TYPEDB_PASSWORD  required for any server that is not on this machine
    TYPEDB_TLS       true/false. Default: on, except for a server on this machine,
                     so a password is never sent unencrypted by accident.
"""
from __future__ import annotations

import os
import threading
import time
from urllib.parse import urlsplit

DEFAULT_ADDRESS = "localhost:1729"
DEFAULT_DB = "localloop"
REQUEST_TIMEOUT_MS = 5_000   # API reads: give up and use SQLite rather than hang
RETRY_AFTER_S = 30.0         # after a failure, skip the graph for this long

_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}


class BrainConfigError(RuntimeError):
    """The TypeDB settings are unusable. Messages never contain a secret."""


class BrainUnavailable(RuntimeError):
    """TypeDB failed a moment ago; the caller should use its fallback."""


def address_from_env() -> str:
    # Coolify can inject declared-but-empty variables: blank means unset.
    return os.getenv("TYPEDB_ADDRESS") or DEFAULT_ADDRESS


def database_from_env() -> str:
    return os.getenv("TYPEDB_DB") or DEFAULT_DB


def _is_local(address: str) -> bool:
    target = address if "://" in address else f"//{address}"
    return (urlsplit(target).hostname or "") in _LOCAL_HOSTS


def _tls_enabled(address: str) -> bool:
    value = (os.getenv("TYPEDB_TLS") or "").strip().lower()
    if not value:
        return not _is_local(address)
    if value in ("1", "true", "yes", "on"):
        return True
    if value in ("0", "false", "no", "off"):
        return False
    raise BrainConfigError("TYPEDB_TLS must be true or false")


def open_driver(address: str | None = None, *, request_timeout_ms: int | None = None):
    """Open a TypeDB 3 driver. Use as a context manager, or call close()."""
    from typedb.driver import (  # type: ignore[import]
        Credentials, DriverOptions, DriverTlsConfig, TypeDB)

    address = address or address_from_env()
    password = os.getenv("TYPEDB_PASSWORD")
    if not password:
        if not _is_local(address):
            raise BrainConfigError("TYPEDB_PASSWORD is not set")
        password = "password"  # TypeDB's documented default on a fresh local install
    tls = (DriverTlsConfig.enabled_with_native_root_ca()
           if _tls_enabled(address) else DriverTlsConfig.disabled())
    return TypeDB.driver(
        address,
        Credentials(os.getenv("TYPEDB_USERNAME") or "admin", password),
        DriverOptions(tls, request_timeout_millis=request_timeout_ms),
    )


def tql(value: str) -> str:
    """Quote text as a TypeQL string literal, so data can never become a query."""
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def query_rows(tx, query: str, *names: str) -> list[tuple]:
    """Run a match query and return the named values, row by row: an attribute's
    value, or a type's name (for `isa! $kind`)."""
    def plain(concept):
        return concept.get_label() if concept.is_type() else concept.get_value()

    return [
        tuple(plain(row.get(name)) for name in names)
        for row in tx.query(query).resolve().as_concept_rows()
    ]


# ── Shared read connection for the API ──────────────────────────────────────
# Opening a driver logs in over the network, too slow to repeat per request.

_lock = threading.Lock()
_shared = None
_retry_at = 0.0


def reset() -> None:
    """Drop the shared connection and forget the last failure."""
    global _shared, _retry_at
    with _lock:
        driver, _shared, _retry_at = _shared, None, 0.0
    _close(driver)


def _close(driver) -> None:
    if driver is not None:
        try:
            driver.close()
        except Exception:  # already broken: nothing left to release
            pass


def read(query: str, *names: str) -> list[tuple]:
    """Run one read query on the shared connection. Raises on any failure."""
    global _shared, _retry_at
    from typedb.driver import TransactionType  # type: ignore[import]

    with _lock:
        if time.monotonic() < _retry_at:
            raise BrainUnavailable("graph skipped after a recent failure")
        try:
            if _shared is None:
                _shared = open_driver(request_timeout_ms=REQUEST_TIMEOUT_MS)
        except Exception:
            _retry_at = time.monotonic() + RETRY_AFTER_S
            raise
        driver = _shared
    try:
        with driver.transaction(database_from_env(), TransactionType.READ) as tx:
            return query_rows(tx, query, *names)
    except Exception:
        with _lock:
            _retry_at = time.monotonic() + RETRY_AFTER_S
            if _shared is driver:
                _shared = None
        _close(driver)
        raise
