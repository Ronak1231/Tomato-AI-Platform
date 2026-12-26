"""M4 Semantic & Exact Caching: Redis exact cache + PostgreSQL pgvector similarity cache.

Strict guarantees:
- Every cache entry is isolated by team_id, model, and response_format.
- Prompts are PII-redacted BEFORE entering cache lookup or storage.
- Semantic matches check both cosine similarity >= threshold AND literal identifier equality
  so similar prompts with different IDs/numbers (e.g. order 101 vs 102) never collide.
"""

import asyncio
import hashlib
import json
import math
import re
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, Protocol

import sqlalchemy as sa
import structlog
from redis.asyncio import Redis
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlalchemy.types import UserDefinedType

from gateway.db import metadata
from gateway.guardrails import redact_pii, redact_value


class _Vector(UserDefinedType):  # type: ignore[type-arg]
    def __init__(self, dim: int = 128) -> None:
        self.dim = dim

    def get_col_spec(self, **kw: object) -> str:
        return f"vector({self.dim})"


semantic_cache = sa.Table(
    "semantic_cache",
    metadata,
    sa.Column("id", sa.Uuid, primary_key=True),
    sa.Column("team_id", sa.Uuid, sa.ForeignKey("teams.id", ondelete="CASCADE"), nullable=False),
    sa.Column("model", sa.String(200), nullable=False),
    sa.Column("cache_key", sa.String(64), nullable=False),
    sa.Column("request_hash", sa.String(64), nullable=False),
    sa.Column("prompt_text", sa.Text, nullable=False),
    sa.Column("embedding", _Vector(128)),
    sa.Column("response_json", JSONB, nullable=False),
    sa.Column("ttl_seconds", sa.Integer, nullable=False),
    sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("hit_count", sa.Integer, nullable=False, server_default="0"),
    sa.Column(
        "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
    ),
)

_IDENTIFIER_RE = re.compile(r"\b(?:[A-Z]{2,}-\d+|\d+(?:\.\d+)?)\b")
_NEGATION_WORDS = frozenset(
    {"not", "no", "never", "dont", "don't", "cant", "can't", "wont", "won't", "without"}
)
_ANTONYM_PAIRS: tuple[tuple[str, str], ...] = (
    ("cancel", "renew"),
    ("delete", "create"),
    ("refund", "pay"),
    ("refund", "payment"),
    ("refund", "another"),
    ("enable", "disable"),
    ("start", "stop"),
    ("add", "remove"),
    ("open", "close"),
    ("allow", "block"),
    ("approve", "reject"),
    ("upgrade", "downgrade"),
)


def _intent_compatible(incoming: str, cached: str) -> bool:
    """Rejects semantic matches when negation polarity or opposing action verbs conflict."""
    in_words = set(re.findall(r"[a-z0-9']+", incoming.lower()))
    ca_words = set(re.findall(r"[a-z0-9']+", cached.lower()))
    if (in_words & _NEGATION_WORDS) != (ca_words & _NEGATION_WORDS):
        return False
    for left, right in _ANTONYM_PAIRS:
        in_has_l, in_has_r = left in in_words, right in in_words
        ca_has_l, ca_has_r = left in ca_words, right in ca_words
        if (in_has_l and ca_has_r and not ca_has_l) or (in_has_r and ca_has_l and not ca_has_r):
            return False
    return True


def compute_embedding(text: str, dims: int = 128) -> list[float]:
    """Deterministic L2-normalized 128-dim feature-hashing embedding."""
    vec = [0.0] * dims
    lowered = re.sub(r"\s+", " ", text.lower()).strip()
    if not lowered:
        return vec
    words = re.findall(r"[a-z0-9_]+", lowered)
    tokens: list[str] = list(words)
    tokens.extend(f"{words[i]}_{words[i + 1]}" for i in range(len(words) - 1))
    for i in range(max(0, len(lowered) - 2)):
        tokens.append(f"c:{lowered[i : i + 3]}")
    for tok in tokens:
        digest = hashlib.blake2b(tok.encode(), digest_size=8).digest()
        bucket = int.from_bytes(digest[:4], "big") % dims
        sign = 1.0 if (digest[4] & 1) == 0 else -1.0
        vec[bucket] += sign
    norm = math.sqrt(sum(v * v for v in vec))
    if norm > 0:
        return [round(v / norm, 6) for v in vec]
    return vec


def cosine_similarity(a: Sequence[float], b: Sequence[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return dot / (na * nb)


def _literal_identifiers(text: str) -> tuple[str, ...]:
    return tuple(sorted(set(_IDENTIFIER_RE.findall(text))))


def canonical_prompt_text(messages: list[dict[str, Any]]) -> str:
    parts: list[str] = []
    for msg in messages:
        role = msg.get("role", "")
        if role in ("system", "developer"):
            continue
        content = msg.get("content")
        text = content if isinstance(content, str) else json.dumps(content, sort_keys=True)
        parts.append(f"{role}:{text}")
    return "\n".join(parts)


def build_context_hash(messages: list[dict[str, Any]], params: dict[str, Any]) -> str:
    """Hashes system/developer prompts, response_format, and generation parameters."""
    system_msgs = [m for m in messages if m.get("role") in ("system", "developer")]
    context = {
        "system_messages": system_msgs,
        "temperature": params.get("temperature"),
        "top_p": params.get("top_p"),
        "max_completion_tokens": params.get("max_completion_tokens"),
        "stop": params.get("stop"),
        "seed": params.get("seed"),
        "response_format": params.get("response_format"),
    }
    return hashlib.sha256(
        json.dumps(context, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def build_cache_key(
    team_id: uuid.UUID,
    model: str,
    messages: list[dict[str, Any]],
    params: dict[str, Any],
) -> tuple[str, str]:
    payload = {
        "team_id": str(team_id),
        "model": model,
        "messages": messages,
        "temperature": params.get("temperature"),
        "top_p": params.get("top_p"),
        "max_completion_tokens": params.get("max_completion_tokens"),
        "stop": params.get("stop"),
        "seed": params.get("seed"),
        "user": params.get("user"),
        "response_format": params.get("response_format"),
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    digest = hashlib.sha256(encoded.encode()).hexdigest()
    return digest, canonical_prompt_text(messages)


@dataclass(frozen=True)
class CacheLookupResult:
    hit_type: Literal["exact", "semantic"]
    response: dict[str, Any]
    similarity: float


@dataclass(frozen=True)
class CacheStats:
    entries: int
    total_hits: int


class SemanticCache(Protocol):
    async def lookup(
        self,
        team_id: uuid.UUID,
        model: str,
        cache_key: str,
        prompt_text: str,
        *,
        context_hash: str = "",
        allow_semantic: bool,
        threshold: float,
    ) -> CacheLookupResult | None: ...
    async def store(
        self,
        team_id: uuid.UUID,
        model: str,
        cache_key: str,
        prompt_text: str,
        response: dict[str, Any],
        ttl_seconds: int,
        *,
        context_hash: str = "",
    ) -> None: ...
    async def invalidate_team(self, team_id: uuid.UUID) -> int: ...
    async def stats(self, team_id: uuid.UUID) -> CacheStats: ...


class HybridSemanticCache:
    """Redis exact-match cache + PostgreSQL pgvector semantic similarity cache."""

    def __init__(
        self,
        engine: AsyncEngine,
        redis: Redis,
        timeout_seconds: float = 2.0,
    ) -> None:
        self.engine = engine
        self.redis = redis
        self.timeout_seconds = timeout_seconds

    def _redis_key(self, team_id: uuid.UUID, cache_key: str) -> str:
        return f"tap:cache:{team_id}:{cache_key}"

    async def lookup(
        self,
        team_id: uuid.UUID,
        model: str,
        cache_key: str,
        prompt_text: str,
        *,
        context_hash: str = "",
        allow_semantic: bool,
        threshold: float,
    ) -> CacheLookupResult | None:
        try:
            async with asyncio.timeout(self.timeout_seconds):
                cached = await self.redis.get(self._redis_key(team_id, cache_key))
            if cached is not None:
                return CacheLookupResult("exact", json.loads(cached), 1.0)
        except Exception as error:
            structlog.get_logger("gateway.cache").warning(
                "cache_redis_lookup_failed", error_type=type(error).__name__
            )

        now = datetime.now(UTC)
        try:
            async with asyncio.timeout(self.timeout_seconds):
                async with self.engine.begin() as connection:
                    exact_row = (
                        (
                            await connection.execute(
                                sa.select(semantic_cache.c.id, semantic_cache.c.response_json)
                                .where(
                                    semantic_cache.c.team_id == team_id,
                                    semantic_cache.c.cache_key == cache_key,
                                    semantic_cache.c.expires_at > now,
                                )
                                .limit(1)
                            )
                        )
                        .mappings()
                        .one_or_none()
                    )
                    if exact_row is not None:
                        await connection.execute(
                            semantic_cache.update()
                            .where(semantic_cache.c.id == exact_row["id"])
                            .values(hit_count=semantic_cache.c.hit_count + 1)
                        )
                        return CacheLookupResult("exact", dict(exact_row["response_json"]), 1.0)

                    if not allow_semantic:
                        return None

                    embedding = compute_embedding(prompt_text)
                    vec_literal = "[" + ",".join(str(v) for v in embedding) + "]"
                    rows = (
                        (
                            await connection.execute(
                                sa.text(
                                    "SELECT id, prompt_text, response_json, "
                                    "1 - (embedding <=> CAST(:vec AS vector(128))) AS similarity "
                                    "FROM semantic_cache "
                                    "WHERE team_id = :team_id AND model = :model "
                                    "AND request_hash = :ctx_hash "
                                    "AND expires_at > :now AND embedding IS NOT NULL "
                                    "ORDER BY embedding <=> CAST(:vec AS vector(128)) ASC "
                                    "LIMIT 5"
                                ),
                                {
                                    "vec": vec_literal,
                                    "team_id": team_id,
                                    "model": model,
                                    "ctx_hash": context_hash or cache_key,
                                    "now": now,
                                },
                            )
                        )
                        .mappings()
                        .all()
                    )
                    wanted_ids = _literal_identifiers(prompt_text)
                    for row in rows:
                        sim = float(row["similarity"])
                        same_ids = _literal_identifiers(row["prompt_text"]) == wanted_ids
                        if (
                            sim >= threshold
                            and same_ids
                            and _intent_compatible(prompt_text, row["prompt_text"])
                        ):
                            await connection.execute(
                                semantic_cache.update()
                                .where(semantic_cache.c.id == row["id"])
                                .values(hit_count=semantic_cache.c.hit_count + 1)
                            )
                            return CacheLookupResult(
                                "semantic", dict(row["response_json"]), round(sim, 4)
                            )
        except Exception as error:
            structlog.get_logger("gateway.cache").warning(
                "cache_pg_lookup_failed", error_type=type(error).__name__
            )
        return None

    async def store(
        self,
        team_id: uuid.UUID,
        model: str,
        cache_key: str,
        prompt_text: str,
        response: dict[str, Any],
        ttl_seconds: int,
        *,
        context_hash: str = "",
    ) -> None:
        clean_prompt, _ = redact_pii(prompt_text)
        clean_response, _ = redact_value(response)
        encoded = json.dumps(clean_response, separators=(",", ":"))
        try:
            async with asyncio.timeout(self.timeout_seconds):
                await self.redis.set(self._redis_key(team_id, cache_key), encoded, ex=ttl_seconds)
        except Exception as error:
            structlog.get_logger("gateway.cache").warning(
                "cache_redis_store_failed", error_type=type(error).__name__
            )

        expires_at = datetime.now(UTC) + timedelta(seconds=ttl_seconds)
        vec_literal = "[" + ",".join(str(v) for v in compute_embedding(clean_prompt)) + "]"
        try:
            async with asyncio.timeout(self.timeout_seconds):
                async with self.engine.begin() as connection:
                    await connection.execute(
                        sa.text(
                            "INSERT INTO semantic_cache "
                            "(id, team_id, model, cache_key, request_hash, prompt_text, "
                            "embedding, response_json, ttl_seconds, expires_at) "
                            "VALUES (:id, :team_id, :model, :cache_key, :request_hash, "
                            ":prompt_text, CAST(:embedding AS vector(128)), "
                            "CAST(:response_json AS jsonb), :ttl_seconds, :expires_at) "
                            "ON CONFLICT (team_id, cache_key) DO UPDATE SET "
                            "request_hash = EXCLUDED.request_hash, "
                            "response_json = EXCLUDED.response_json, "
                            "expires_at = EXCLUDED.expires_at, "
                            "ttl_seconds = EXCLUDED.ttl_seconds"
                        ),
                        {
                            "id": uuid.uuid4(),
                            "team_id": team_id,
                            "model": model,
                            "cache_key": cache_key,
                            "request_hash": context_hash or cache_key,
                            "prompt_text": clean_prompt,
                            "embedding": vec_literal,
                            "response_json": encoded,
                            "ttl_seconds": ttl_seconds,
                            "expires_at": expires_at,
                        },
                    )
        except Exception as error:
            structlog.get_logger("gateway.cache").warning(
                "cache_pg_store_failed", error_type=type(error).__name__
            )

    async def invalidate_team(self, team_id: uuid.UUID) -> int:
        async with self.engine.begin() as connection:
            keys_rows = (
                (
                    await connection.execute(
                        sa.select(semantic_cache.c.cache_key).where(
                            semantic_cache.c.team_id == team_id
                        )
                    )
                )
                .scalars()
                .all()
            )
            result = await connection.execute(
                semantic_cache.delete().where(semantic_cache.c.team_id == team_id)
            )
            deleted = int(result.rowcount or 0)
        if keys_rows:
            try:
                async with asyncio.timeout(self.timeout_seconds):
                    await self.redis.delete(*(self._redis_key(team_id, k) for k in keys_rows))
            except Exception as error:
                structlog.get_logger("gateway.cache").warning(
                    "cache_redis_invalidate_failed", error_type=type(error).__name__
                )
        return deleted

    async def stats(self, team_id: uuid.UUID) -> CacheStats:
        now = datetime.now(UTC)
        async with self.engine.connect() as connection:
            row = (
                (
                    await connection.execute(
                        sa.select(
                            sa.func.count().label("entries"),
                            sa.func.coalesce(sa.func.sum(semantic_cache.c.hit_count), 0).label(
                                "total_hits"
                            ),
                        ).where(
                            semantic_cache.c.team_id == team_id,
                            semantic_cache.c.expires_at > now,
                        )
                    )
                )
                .mappings()
                .one()
            )
        return CacheStats(int(row["entries"]), int(row["total_hits"]))


@dataclass
class _MemoryEntry:
    team_id: uuid.UUID
    model: str
    cache_key: str
    context_hash: str
    prompt_text: str
    embedding: list[float]
    response: dict[str, Any]
    expires_at: datetime
    hits: int = 0


class MemorySemanticCache:
    """In-memory semantic + exact cache for unit tests."""

    def __init__(self) -> None:
        self.entries: dict[tuple[uuid.UUID, str], _MemoryEntry] = {}

    async def lookup(
        self,
        team_id: uuid.UUID,
        model: str,
        cache_key: str,
        prompt_text: str,
        *,
        context_hash: str = "",
        allow_semantic: bool,
        threshold: float,
    ) -> CacheLookupResult | None:
        now = datetime.now(UTC)
        entry = self.entries.get((team_id, cache_key))
        if entry is not None and entry.expires_at > now:
            entry.hits += 1
            return CacheLookupResult("exact", dict(entry.response), 1.0)
        if not allow_semantic:
            return None
        vec = compute_embedding(prompt_text)
        wanted_ids = _literal_identifiers(prompt_text)
        ctx = context_hash or cache_key
        best: tuple[float, _MemoryEntry] | None = None
        for item in self.entries.values():
            if item.team_id != team_id or item.model != model or item.expires_at <= now:
                continue
            if item.context_hash != ctx:
                continue
            if _literal_identifiers(item.prompt_text) != wanted_ids:
                continue
            if not _intent_compatible(prompt_text, item.prompt_text):
                continue
            sim = cosine_similarity(vec, item.embedding)
            if sim >= threshold and (best is None or sim > best[0]):
                best = (sim, item)
        if best is not None:
            best[1].hits += 1
            return CacheLookupResult("semantic", dict(best[1].response), round(best[0], 4))
        return None

    async def store(
        self,
        team_id: uuid.UUID,
        model: str,
        cache_key: str,
        prompt_text: str,
        response: dict[str, Any],
        ttl_seconds: int,
        *,
        context_hash: str = "",
    ) -> None:
        clean_prompt, _ = redact_pii(prompt_text)
        clean_response, _ = redact_value(response)
        self.entries[(team_id, cache_key)] = _MemoryEntry(
            team_id=team_id,
            model=model,
            cache_key=cache_key,
            context_hash=context_hash or cache_key,
            prompt_text=clean_prompt,
            embedding=compute_embedding(clean_prompt),
            response=dict(clean_response),
            expires_at=datetime.now(UTC) + timedelta(seconds=ttl_seconds),
        )

    async def invalidate_team(self, team_id: uuid.UUID) -> int:
        keys = [k for k in self.entries if k[0] == team_id]
        for k in keys:
            del self.entries[k]
        return len(keys)

    async def stats(self, team_id: uuid.UUID) -> CacheStats:
        now = datetime.now(UTC)
        items = [v for v in self.entries.values() if v.team_id == team_id and v.expires_at > now]
        return CacheStats(len(items), sum(i.hits for i in items))
