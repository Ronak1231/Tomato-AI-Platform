"""Control-plane authentication, scrypt password hashing, HMAC-SHA256 JWTs, RBAC, and audit log."""

import asyncio
import base64
import hashlib
import hmac
import ipaddress
import json
import secrets
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated, Any, Literal, Protocol

import sqlalchemy as sa
import structlog
from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine

from gateway.config import Settings
from gateway.db import metadata
from gateway.errors import ApiError
from gateway.ratelimit import RateLimiter

Role = Literal["admin", "team_user"]

users = sa.Table(
    "users",
    metadata,
    sa.Column("id", sa.Uuid, primary_key=True),
    sa.Column("email", sa.String(254), nullable=False, unique=True),
    sa.Column("name", sa.String(200), nullable=False),
    sa.Column("password_hash", sa.String(256), nullable=False),
    sa.Column("role", sa.String(32), nullable=False),
    sa.Column("team_id", sa.Uuid, sa.ForeignKey("teams.id", ondelete="SET NULL"), nullable=True),
    sa.Column("is_active", sa.Boolean, nullable=False, server_default=sa.true()),
    sa.Column(
        "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
    ),
    sa.Column("last_login_at", sa.DateTime(timezone=True)),
)

audit_logs = sa.Table(
    "audit_logs",
    metadata,
    sa.Column("id", sa.Uuid, primary_key=True),
    sa.Column(
        "actor_user_id", sa.Uuid, sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    ),
    sa.Column("actor_email", sa.String(254)),
    sa.Column("action", sa.String(80), nullable=False),
    sa.Column("resource_type", sa.String(80), nullable=False),
    sa.Column("resource_id", sa.String(128)),
    sa.Column("detail", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
    sa.Column(
        "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
    ),
)

auth_bootstrap = sa.Table(
    "auth_bootstrap",
    metadata,
    sa.Column("id", sa.Integer, primary_key=True),
    sa.Column(
        "bootstrapped_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.func.now(),
    ),
)

revoked_tokens = sa.Table(
    "revoked_tokens",
    metadata,
    sa.Column("jti", sa.Uuid, primary_key=True),
    sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column(
        "revoked_at",
        sa.DateTime(timezone=True),
        nullable=False,
        server_default=sa.func.now(),
    ),
)


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=16384, r=8, p=1)
    return f"scrypt$16384$8$1${salt.hex()}${digest.hex()}"


def verify_password(password: str, encoded: str) -> bool:
    try:
        scheme, n_s, r_s, p_s, salt_hex, hash_hex = encoded.split("$")
        if scheme != "scrypt":
            return False
        derived = hashlib.scrypt(
            password.encode("utf-8"),
            salt=bytes.fromhex(salt_hex),
            n=int(n_s),
            r=int(r_s),
            p=int(p_s),
        )
        return hmac.compare_digest(derived.hex(), hash_hex)
    except Exception:
        return False


async def hash_password_async(password: str) -> str:
    return await asyncio.to_thread(hash_password, password)


async def verify_password_async(password: str, encoded: str) -> bool:
    return await asyncio.to_thread(verify_password, password, encoded)


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(data: str) -> bytes:
    pad = "=" * ((4 - len(data) % 4) % 4)
    return base64.urlsafe_b64decode(data + pad)


def _jwt_secret(settings: Settings) -> bytes:
    if settings.admin_jwt_secret is not None:
        return settings.admin_jwt_secret.get_secret_value().encode("utf-8")
    if settings.api_key_pepper is not None:
        return hashlib.sha256(
            b"tap-jwt:" + settings.api_key_pepper.get_secret_value().encode("utf-8")
        ).digest()
    raise ApiError(503, "auth_not_configured", "Control-plane authentication is not configured.")


def issue_token(
    settings: Settings,
    user_id: uuid.UUID,
    email: str,
    role: Role,
    team_id: uuid.UUID | None,
    ttl_seconds: int = 86400,
) -> str:
    now = int(time.time())
    header = _b64url(json.dumps({"alg": "HS256", "typ": "JWT"}, separators=(",", ":")).encode())
    payload = _b64url(
        json.dumps(
            {
                "jti": str(uuid.uuid4()),
                "sub": str(user_id),
                "email": email,
                "role": role,
                "team_id": str(team_id) if team_id else None,
                "iat": now,
                "exp": now + ttl_seconds,
            },
            separators=(",", ":"),
        ).encode()
    )
    signing_input = f"{header}.{payload}".encode("ascii")
    sig = hmac.new(_jwt_secret(settings), signing_input, hashlib.sha256).digest()
    return f"{header}.{payload}.{_b64url(sig)}"


def decode_token(settings: Settings, token: str) -> dict[str, Any]:
    parts = token.split(".")
    if len(parts) != 3:
        raise ApiError(401, "invalid_session", "Invalid or expired session token.")
    header_b64, payload_b64, sig_b64 = parts
    signing_input = f"{header_b64}.{payload_b64}".encode("ascii")
    expected = hmac.new(_jwt_secret(settings), signing_input, hashlib.sha256).digest()
    try:
        actual = _b64url_decode(sig_b64)
        if not hmac.compare_digest(actual, expected):
            raise ValueError("bad sig")
        payload: dict[str, Any] = json.loads(_b64url_decode(payload_b64))
    except Exception:
        raise ApiError(401, "invalid_session", "Invalid or expired session token.") from None
    if int(payload.get("exp", 0)) < int(time.time()):
        raise ApiError(401, "session_expired", "Session has expired. Please sign in again.")
    return payload


@dataclass(frozen=True)
class UserRecord:
    id: uuid.UUID
    email: str
    name: str
    password_hash: str
    role: Role
    team_id: uuid.UUID | None
    is_active: bool
    created_at: datetime | None = None
    last_login_at: datetime | None = None


@dataclass(frozen=True)
class AuditRecord:
    id: uuid.UUID
    actor_user_id: uuid.UUID | None
    actor_email: str | None
    action: str
    resource_type: str
    resource_id: str | None
    detail: dict[str, Any]
    created_at: datetime


class UserStore(Protocol):
    async def count_users(self) -> int: ...
    async def claim_bootstrap(
        self, email: str, name: str, password_hash: str
    ) -> UserRecord | None: ...
    async def revoke_token(self, jti: uuid.UUID, expires_at: datetime) -> None: ...
    async def is_token_revoked(self, jti: uuid.UUID) -> bool: ...
    async def find_by_email(self, email: str) -> UserRecord | None: ...
    async def find_by_id(self, user_id: uuid.UUID) -> UserRecord | None: ...
    async def create_user(
        self,
        email: str,
        name: str,
        password_hash: str,
        role: Role,
        team_id: uuid.UUID | None = None,
    ) -> UserRecord: ...
    async def list_users(self) -> list[UserRecord]: ...
    async def touch_login(self, user_id: uuid.UUID) -> None: ...
    async def write_audit(
        self,
        actor: UserRecord | None,
        action: str,
        resource_type: str,
        resource_id: str | None,
        detail: dict[str, Any] | None = None,
    ) -> None: ...
    async def list_audits(self, limit: int = 100) -> list[AuditRecord]: ...


class SqlUserStore:
    def __init__(self, engine: AsyncEngine) -> None:
        self.engine = engine

    async def count_users(self) -> int:
        async with self.engine.connect() as connection:
            return int(
                (await connection.scalar(sa.select(sa.func.count()).select_from(users))) or 0
            )

    async def claim_bootstrap(self, email: str, name: str, password_hash: str) -> UserRecord | None:
        uid = uuid.uuid4()
        now = datetime.now(UTC)
        clean_email = email.lower().strip()
        clean_name = name.strip()
        try:
            async with self.engine.begin() as connection:
                await connection.execute(auth_bootstrap.insert().values(id=1, bootstrapped_at=now))
                existing = await connection.scalar(sa.select(sa.func.count()).select_from(users))
                if existing and int(existing) > 0:
                    raise IntegrityError("users_already_exist", None, Exception("already exists"))
                await connection.execute(
                    users.insert().values(
                        id=uid,
                        email=clean_email,
                        name=clean_name,
                        password_hash=password_hash,
                        role="admin",
                        team_id=None,
                        is_active=True,
                        created_at=now,
                    )
                )
        except IntegrityError:
            return None
        return UserRecord(uid, clean_email, clean_name, password_hash, "admin", None, True, now)

    async def revoke_token(self, jti: uuid.UUID, expires_at: datetime) -> None:
        now = datetime.now(UTC)
        async with self.engine.begin() as connection:
            await connection.execute(
                revoked_tokens.delete().where(revoked_tokens.c.expires_at < now)
            )
            exists = await connection.scalar(
                sa.select(revoked_tokens.c.jti).where(revoked_tokens.c.jti == jti)
            )
            if exists is None:
                await connection.execute(
                    revoked_tokens.insert().values(jti=jti, expires_at=expires_at, revoked_at=now)
                )

    async def is_token_revoked(self, jti: uuid.UUID) -> bool:
        async with self.engine.connect() as connection:
            found = await connection.scalar(
                sa.select(revoked_tokens.c.jti).where(revoked_tokens.c.jti == jti)
            )
        return found is not None

    async def find_by_email(self, email: str) -> UserRecord | None:
        async with self.engine.connect() as connection:
            row = (
                (
                    await connection.execute(
                        sa.select(users).where(sa.func.lower(users.c.email) == email.lower())
                    )
                )
                .mappings()
                .one_or_none()
            )
        return UserRecord(**row) if row else None

    async def find_by_id(self, user_id: uuid.UUID) -> UserRecord | None:
        async with self.engine.connect() as connection:
            row = (
                (await connection.execute(sa.select(users).where(users.c.id == user_id)))
                .mappings()
                .one_or_none()
            )
        return UserRecord(**row) if row else None

    async def create_user(
        self,
        email: str,
        name: str,
        password_hash: str,
        role: Role,
        team_id: uuid.UUID | None = None,
    ) -> UserRecord:
        uid = uuid.uuid4()
        now = datetime.now(UTC)
        async with self.engine.begin() as connection:
            await connection.execute(
                users.insert().values(
                    id=uid,
                    email=email.lower().strip(),
                    name=name.strip(),
                    password_hash=password_hash,
                    role=role,
                    team_id=team_id,
                    is_active=True,
                    created_at=now,
                )
            )
        return UserRecord(
            uid, email.lower().strip(), name.strip(), password_hash, role, team_id, True, now
        )

    async def list_users(self) -> list[UserRecord]:
        async with self.engine.connect() as connection:
            rows = (
                (await connection.execute(sa.select(users).order_by(users.c.created_at.desc())))
                .mappings()
                .all()
            )
        return [UserRecord(**r) for r in rows]

    async def touch_login(self, user_id: uuid.UUID) -> None:
        async with self.engine.begin() as connection:
            await connection.execute(
                users.update().where(users.c.id == user_id).values(last_login_at=sa.func.now())
            )

    async def write_audit(
        self,
        actor: UserRecord | None,
        action: str,
        resource_type: str,
        resource_id: str | None,
        detail: dict[str, Any] | None = None,
    ) -> None:
        async with self.engine.begin() as connection:
            await connection.execute(
                audit_logs.insert().values(
                    id=uuid.uuid4(),
                    actor_user_id=actor.id if actor else None,
                    actor_email=actor.email if actor else None,
                    action=action,
                    resource_type=resource_type,
                    resource_id=resource_id,
                    detail=detail or {},
                )
            )

    async def list_audits(self, limit: int = 100) -> list[AuditRecord]:
        async with self.engine.connect() as connection:
            rows = (
                (
                    await connection.execute(
                        sa.select(audit_logs).order_by(audit_logs.c.created_at.desc()).limit(limit)
                    )
                )
                .mappings()
                .all()
            )
        return [AuditRecord(**r) for r in rows]


class MemoryUserStore:
    def __init__(self) -> None:
        self.users: dict[uuid.UUID, UserRecord] = {}
        self.audits: list[AuditRecord] = []
        self.bootstrapped = False
        self.revoked_jtis: dict[uuid.UUID, datetime] = {}

    async def count_users(self) -> int:
        return len(self.users)

    async def claim_bootstrap(self, email: str, name: str, password_hash: str) -> UserRecord | None:
        if self.bootstrapped or len(self.users) > 0:
            return None
        self.bootstrapped = True
        return await self.create_user(email, name, password_hash, "admin", None)

    async def revoke_token(self, jti: uuid.UUID, expires_at: datetime) -> None:
        self.revoked_jtis[jti] = expires_at

    async def is_token_revoked(self, jti: uuid.UUID) -> bool:
        return jti in self.revoked_jtis

    async def find_by_email(self, email: str) -> UserRecord | None:
        lower = email.lower().strip()
        return next((u for u in self.users.values() if u.email == lower), None)

    async def find_by_id(self, user_id: uuid.UUID) -> UserRecord | None:
        return self.users.get(user_id)

    async def create_user(
        self,
        email: str,
        name: str,
        password_hash: str,
        role: Role,
        team_id: uuid.UUID | None = None,
    ) -> UserRecord:
        uid = uuid.uuid4()
        rec = UserRecord(
            uid,
            email.lower().strip(),
            name.strip(),
            password_hash,
            role,
            team_id,
            True,
            datetime.now(UTC),
        )
        self.users[uid] = rec
        return rec

    async def list_users(self) -> list[UserRecord]:
        return list(self.users.values())

    async def touch_login(self, user_id: uuid.UUID) -> None:
        pass

    async def write_audit(
        self,
        actor: UserRecord | None,
        action: str,
        resource_type: str,
        resource_id: str | None,
        detail: dict[str, Any] | None = None,
    ) -> None:
        self.audits.insert(
            0,
            AuditRecord(
                uuid.uuid4(),
                actor.id if actor else None,
                actor.email if actor else None,
                action,
                resource_type,
                resource_id,
                detail or {},
                datetime.now(UTC),
            ),
        )

    async def list_audits(self, limit: int = 100) -> list[AuditRecord]:
        return self.audits[:limit]


async def bootstrap_admin_user(settings: Settings, store: UserStore) -> None:
    if not settings.admin_bootstrap_email or not settings.admin_bootstrap_password:
        return
    try:
        pw_hash = await hash_password_async(settings.admin_bootstrap_password.get_secret_value())
        user = await store.claim_bootstrap(
            settings.admin_bootstrap_email, "Platform Administrator", pw_hash
        )
        if user is not None:
            structlog.get_logger("gateway.auth").info("admin_user_bootstrapped")
    except Exception as error:
        structlog.get_logger("gateway.auth").warning(
            "admin_bootstrap_skipped", error_type=type(error).__name__
        )


def _user_store(request: Request) -> UserStore:
    return request.app.state.user_store  # type: ignore[no-any-return]


def _extract_token(request: Request) -> str:
    scheme, _, token = request.headers.get("Authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        token = request.cookies.get("tap_session", "")
    return token.strip()


async def _check_jti_revoked(request: Request, jti_raw: Any) -> bool:
    if not jti_raw:
        return True
    try:
        jti = uuid.UUID(str(jti_raw))
    except ValueError:
        return True
    settings: Settings = request.app.state.settings
    redis = getattr(request.app.state, "redis", None)
    if redis is not None:
        try:
            async with asyncio.timeout(settings.dependency_timeout_seconds):
                val = await redis.get(f"tap:revoked:{jti}")
            if val:
                return True
        except Exception as error:
            structlog.get_logger("gateway.auth").warning(
                "redis_revocation_check_failed", error_type=type(error).__name__
            )
    try:
        return bool(await _user_store(request).is_token_revoked(jti))
    except Exception as error:
        structlog.get_logger("gateway.auth").error(
            "revocation_store_unavailable", error_type=type(error).__name__
        )
        raise ApiError(
            503,
            "revocation_check_unavailable",
            "Unable to verify session revocation status.",
        ) from None


async def require_user(request: Request) -> UserRecord:
    settings: Settings = request.app.state.settings
    token = _extract_token(request)
    if not token:
        raise ApiError(401, "unauthenticated", "Authentication required.")
    payload = decode_token(settings, token)
    if await _check_jti_revoked(request, payload.get("jti")):
        raise ApiError(401, "token_revoked", "Session token has been revoked.")
    try:
        uid = uuid.UUID(str(payload["sub"]))
    except ValueError:
        raise ApiError(401, "invalid_session", "Invalid session subject.") from None
    user = await _user_store(request).find_by_id(uid)
    if user is None or not user.is_active:
        raise ApiError(401, "invalid_session", "User account is inactive or missing.")
    return user


async def require_admin(user: Annotated[UserRecord, Depends(require_user)]) -> UserRecord:
    if user.role != "admin":
        raise ApiError(403, "forbidden", "Administrator role required.")
    return user


def resolve_team_scope(user: UserRecord, requested_team_id: uuid.UUID | None) -> uuid.UUID | None:
    if user.role == "admin":
        return requested_team_id
    if user.team_id is None:
        raise ApiError(403, "forbidden", "No team assigned to this user.")
    if requested_team_id is not None and requested_team_id != user.team_id:
        raise ApiError(403, "forbidden", "Access to other teams is forbidden.")
    return user.team_id


router = APIRouter(prefix="/api/auth", tags=["auth"])


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=1, max_length=200)


class BootstrapRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: str = Field(min_length=3, max_length=254)
    name: str = Field(min_length=1, max_length=200)
    password: str = Field(min_length=8, max_length=200)
    bootstrap_token: str = Field(min_length=16, max_length=256)


class UserView(BaseModel):
    id: str
    email: str
    name: str
    role: Role
    team_id: str | None


class LoginResponse(BaseModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"  # noqa: S105
    user: UserView


def _user_view(user: UserRecord) -> UserView:
    return UserView(
        id=str(user.id),
        email=user.email,
        name=user.name,
        role=user.role,
        team_id=str(user.team_id) if user.team_id else None,
    )


_BOOTSTRAP_LOCK = asyncio.Lock()


@router.get("/status")
async def auth_status(request: Request) -> dict[str, bool]:
    """Lets the login page know whether initial admin bootstrap is needed and enabled."""
    settings: Settings = request.app.state.settings
    count = await _user_store(request).count_users()
    return {
        "needs_bootstrap": count == 0,
        "bootstrap_enabled": settings.admin_bootstrap_token is not None,
    }


_RENDER_PRIVATE_PROXY_CIDRS = (
    "127.0.0.0/8,::1/128,10.0.0.0/8,100.64.0.0/10,172.16.0.0/12,192.168.0.0/16"
)
# Cloudflare published edge CIDR blocks used in front of Render's ingress proxy.
_CLOUDFLARE_EDGE_CIDRS = (
    "173.245.48.0/20,103.21.244.0/22,103.22.200.0/22,103.31.4.0/22,141.101.64.0/18,"
    "108.162.192.0/18,190.93.240.0/20,188.114.96.0/20,197.234.240.0/22,198.41.128.0/17,"
    "162.158.0.0/15,104.16.0.0/13,104.24.0.0/14,172.64.0.0/13,131.0.72.0/22,"
    "2400:cb00::/32,2606:4700::/32,2803:f800::/32,2405:b500::/32,2405:8100::/32,"
    "2a06:98c0::/29,2c0f:f248::/32"
)


def _parse_proxy_cidrs(
    raw: str,
) -> tuple[list[ipaddress.IPv4Network | ipaddress.IPv6Network], set[str]]:
    networks: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = []
    literals: set[str] = set()
    for part in raw.split(","):
        token = part.strip()
        if not token:
            continue
        try:
            networks.append(ipaddress.ip_network(token, strict=False))
        except ValueError:
            literals.add(token.lower())
    return (networks, literals)


def _parse_trusted_proxies(
    settings: Settings,
) -> tuple[
    list[ipaddress.IPv4Network | ipaddress.IPv6Network],
    list[ipaddress.IPv4Network | ipaddress.IPv6Network],
    set[str],
]:
    raw = settings.trusted_proxies.strip()
    if raw:
        nets, literals = _parse_proxy_cidrs(raw)
        return (nets, nets, literals)
    if settings.environment == "production":
        peer_nets, literals = _parse_proxy_cidrs(_RENDER_PRIVATE_PROXY_CIDRS)
        hop_nets, _ = _parse_proxy_cidrs(f"{_RENDER_PRIVATE_PROXY_CIDRS},{_CLOUDFLARE_EDGE_CIDRS}")
        return (peer_nets, hop_nets, literals)
    return ([], [], set())


def _is_trusted_proxy(
    host: str,
    networks: list[ipaddress.IPv4Network | ipaddress.IPv6Network],
    literals: set[str],
) -> bool:
    if host.lower() in literals:
        return True
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        return False
    return any(addr in net for net in networks)


def _client_ip(request: Request) -> str:
    client = getattr(request, "client", None)
    peer = str(client.host).strip() if client and getattr(client, "host", None) else "unknown"
    settings: Settings = request.app.state.settings
    peer_networks, hop_networks, literals = _parse_trusted_proxies(settings)
    if not _is_trusted_proxy(peer, peer_networks, literals):
        return peer[:64]

    forwarded = request.headers.get("X-Forwarded-For", "")
    # Walk right-to-left skipping trusted proxy/CDN hops so leftmost spoofed values are ignored.
    for raw_hop in reversed(forwarded.split(",")):
        hop = raw_hop.strip()
        if not hop:
            continue
        try:
            addr = ipaddress.ip_address(hop)
        except ValueError:
            break
        if not any(addr in net for net in hop_networks):
            return str(addr)[:64]
    return peer[:64]


async def _enforce_auth_rate_limit(
    request: Request,
    bucket: str,
    limit: int,
    window_seconds: int = 300,
) -> None:
    limiter: RateLimiter | None = getattr(request.app.state, "rate_limiter", None)
    if limiter is None:
        return
    res = await limiter.check(
        bucket, limit, window_seconds=window_seconds, fail_policy="degraded_local"
    )
    if not res.allowed:
        raise ApiError(
            429,
            "login_rate_limited",
            "Too many authentication attempts. Try again later.",
            headers={"Retry-After": str(res.retry_after_seconds)},
        )


@router.post("/bootstrap", response_model=LoginResponse)
async def bootstrap(request: Request, body: BootstrapRequest) -> LoginResponse:
    settings: Settings = request.app.state.settings
    ip = _client_ip(request)
    await _enforce_auth_rate_limit(request, f"bootstrap:{ip}", limit=10, window_seconds=300)
    if settings.admin_bootstrap_token is None:
        raise ApiError(
            403,
            "bootstrap_disabled",
            "Interactive admin bootstrap is disabled. Configure TAP_ADMIN_BOOTSTRAP_TOKEN or "
            "provision an admin via environment/CLI.",
        )
    if not hmac.compare_digest(
        body.bootstrap_token, settings.admin_bootstrap_token.get_secret_value()
    ):
        raise ApiError(403, "invalid_bootstrap_token", "Invalid bootstrap initialization token.")

    store = _user_store(request)
    pw_hash = await hash_password_async(body.password)
    async with _BOOTSTRAP_LOCK:
        user = await store.claim_bootstrap(body.email, body.name, pw_hash)
    if user is None:
        raise ApiError(409, "already_bootstrapped", "An account already exists. Please sign in.")
    await store.write_audit(user, "user.bootstrap", "user", str(user.id))
    token = issue_token(settings, user.id, user.email, user.role, user.team_id)
    return LoginResponse(access_token=token, user=_user_view(user))


@router.post("/login", response_model=LoginResponse)
async def login(request: Request, body: LoginRequest) -> LoginResponse:
    ip = _client_ip(request)
    email_norm = body.email.lower().strip()
    # Cap both (ip, email) brute-force and single-IP spraying without enabling cross-IP account DoS.
    await _enforce_auth_rate_limit(request, f"login_ip:{ip}", limit=20, window_seconds=300)
    limiter: RateLimiter | None = getattr(request.app.state, "rate_limiter", None)
    if limiter is not None:
        retry_after = await limiter.is_blocked(
            f"login_fail:{ip}:{email_norm}", limit=5, window_seconds=300
        )
        if retry_after > 0:
            raise ApiError(
                429,
                "login_rate_limited",
                "Too many failed login attempts. Try again later.",
                headers={"Retry-After": str(retry_after)},
            )
    store = _user_store(request)
    user = await store.find_by_email(email_norm)
    valid = (
        user is not None
        and user.is_active
        and await verify_password_async(body.password, user.password_hash)
    )
    if not valid or user is None:
        await _enforce_auth_rate_limit(
            request, f"login_fail:{ip}:{email_norm}", limit=5, window_seconds=300
        )
        raise ApiError(401, "invalid_credentials", "Invalid email or password.")
    await store.touch_login(user.id)
    await store.write_audit(user, "user.login", "user", str(user.id))
    token = issue_token(request.app.state.settings, user.id, user.email, user.role, user.team_id)
    return LoginResponse(access_token=token, user=_user_view(user))


@router.post("/logout")
async def logout(request: Request) -> dict[str, str]:
    token = _extract_token(request)
    if token:
        settings: Settings = request.app.state.settings
        try:
            payload = decode_token(settings, token)
        except ApiError:
            return {"status": "ok"}
        jti_raw = payload.get("jti")
        exp = int(payload.get("exp", 0))
        if jti_raw:
            try:
                jti = uuid.UUID(str(jti_raw))
                exp_dt = datetime.fromtimestamp(exp, tz=UTC)
                await _user_store(request).revoke_token(jti, exp_dt)
                redis = getattr(request.app.state, "redis", None)
                ttl = max(1, exp - int(time.time()))
                if redis is not None:
                    try:
                        async with asyncio.timeout(settings.dependency_timeout_seconds):
                            await redis.set(f"tap:revoked:{jti}", "1", ex=ttl)
                    except Exception as error:
                        structlog.get_logger("gateway.auth").warning(
                            "redis_token_revoke_failed", error_type=type(error).__name__
                        )
            except ValueError:
                pass
    return {"status": "ok"}


@router.get("/me", response_model=UserView)
async def me(user: Annotated[UserRecord, Depends(require_user)]) -> UserView:
    return _user_view(user)
