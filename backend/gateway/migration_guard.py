"""Keeps an ordinary Alembic command from changing a remote database."""

import os

from gateway.config import LOCAL_HOSTS

OPT_IN = "TAP_ALLOW_REMOTE_MIGRATION"


def require_migration_allowed(host: str) -> None:
    """A local host passes. A remote host must be named in TAP_ALLOW_REMOTE_MIGRATION.

    Read from the process environment only, so that a line in .env cannot grant it.
    """
    if host in LOCAL_HOSTS or os.environ.get(OPT_IN) == host:
        return
    raise SystemExit(
        "Refusing to run Alembic against a remote database. To do it deliberately, set "
        f"{OPT_IN} to the exact value of TAP_POSTGRES_HOST, in this shell only."
    )
