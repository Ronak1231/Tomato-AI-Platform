"""API keys: tap_<public prefix>_<secret>. Only an HMAC of the whole key is stored."""

import asyncio
import hashlib
import hmac
import re
import secrets
from collections.abc import Awaitable
from typing import TypeVar

import structlog
from fastapi import Request

from gateway.config import Settings
from gateway.db import KeyRecord, NewTeam, TeamStore
from gateway.errors import ApiError

T = TypeVar("T")
_KEY = re.compile(r"tap_([0-9a-f]{12})_[A-Za-z0-9_-]{43}")


def generate_key() -> tuple[str, str]:
    """Returns the plaintext key and its lookup prefix."""
    prefix = secrets.token_hex(6)
    return f"tap_{prefix}_{secrets.token_urlsafe(32)}", prefix


def hash_key(key: str, pepper: str) -> str:
    return hmac.new(pepper.encode(), key.encode(), hashlib.sha256).hexdigest()


def require_pepper(settings: Settings) -> str:
    if settings.api_key_pepper is None:
        raise ApiError(503, "auth_not_configured", "API key authentication is not configured.")
    return settings.api_key_pepper.get_secret_value()


async def query_database(settings: Settings, operation: Awaitable[T]) -> T:
    """Bounds a database call and turns any failure into a safe 503."""
    try:
        async with asyncio.timeout(settings.dependency_timeout_seconds):
            return await operation
    except Exception as error:
        structlog.get_logger("gateway.db").warning(
            "database_unavailable", error_type=type(error).__name__
        )
        raise ApiError(503, "database_unavailable", "The service is unavailable.") from None


async def record_key_use(settings: Settings, store: TeamStore, key: KeyRecord) -> None:
    """Updates last_used_at. A failure must not reject a key that was already verified."""
    try:
        async with asyncio.timeout(settings.dependency_timeout_seconds):
            await store.touch_key(key.key_id)
    except Exception as error:
        structlog.get_logger("gateway.db").warning(
            "key_usage_not_recorded", error_type=type(error).__name__
        )


async def authenticate(request: Request) -> KeyRecord:
    settings: Settings = request.app.state.settings
    scheme, _, key = request.headers.get("Authorization", "").partition(" ")
    key = key.strip()
    match = _KEY.fullmatch(key)
    invalid = ApiError(401, "invalid_api_key", "Missing or invalid API key.")
    if scheme.lower() != "bearer" or match is None:
        raise invalid
    digest = hash_key(key, require_pepper(settings))
    store: TeamStore = request.app.state.store
    record = await query_database(settings, store.find_key(match[1]))
    if record is None or not hmac.compare_digest(digest, record.key_hash):
        raise invalid
    if not record.key_active:
        raise ApiError(403, "api_key_revoked", "This API key has been revoked.")
    if not record.team_active:
        raise ApiError(403, "team_inactive", "This team is inactive.")
    await record_key_use(settings, store, record)
    return record


def new_team(settings: Settings, name: str) -> tuple[str, NewTeam]:
    key, prefix = generate_key()
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:60] or "team"
    team = NewTeam(
        name=name,
        slug=f"{slug}-{secrets.token_hex(4)}",
        key_prefix=prefix,
        key_hash=hash_key(key, require_pepper(settings)),
    )
    return key, team
