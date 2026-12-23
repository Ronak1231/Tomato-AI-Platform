"""TLS behaviour against in-process servers. Needs no PostgreSQL or Redis."""

import asyncio
import ssl
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
import trustme
from pydantic import ValidationError
from redis.exceptions import ConnectionError as RedisConnectionError
from sqlalchemy.exc import SQLAlchemyError

from gateway.config import Settings
from gateway.dependencies import create_engine, create_redis


def make_settings(**values: object) -> Settings:
    base: dict[str, object] = {
        "postgres_password": "unit-test-only",
        "redis_password": "unit-test-only",
        "dependency_timeout_seconds": 2,
    }
    return Settings(_env_file=None, **(base | values))  # type: ignore[arg-type]


@asynccontextmanager
async def tls_server(
    ca: trustme.CA, certificate_host: str, postgres: bool
) -> AsyncIterator[tuple[int, asyncio.Event]]:
    """Yields the port and an event set only when a client completes the handshake."""
    context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    ca.issue_cert(certificate_host).configure_cert(context)
    completed = asyncio.Event()

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            if postgres:  # PostgreSQL asks for TLS before the handshake
                await reader.readexactly(8)
                writer.write(b"S")
                await writer.drain()
            await writer.start_tls(context)
            completed.set()
        except (ssl.SSLError, OSError, asyncio.IncompleteReadError):
            pass
        finally:
            writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    try:
        yield server.sockets[0].getsockname()[1], completed
    finally:
        server.close()


async def connect(name: str, port: int, ca_file: Path) -> None:
    settings = make_settings(
        **{
            f"{name}_host": "127.0.0.1",
            f"{name}_port": port,
            f"{name}_tls": True,
            f"{name}_ca_file": ca_file,
        }
    )
    if name == "postgres":
        engine = create_engine(settings)
        try:
            async with engine.connect():
                pass
        finally:
            await engine.dispose()
    else:
        redis = create_redis(settings)
        try:
            await redis.ping()
        finally:
            await redis.aclose()


CASES = [("postgres", True), ("redis", False)]
FAILURES = (ssl.SSLError, OSError, RedisConnectionError, SQLAlchemyError)


@pytest.mark.parametrize("name,is_postgres", CASES)
async def test_trusted_certificate_completes_handshake(
    tmp_path: Path, name: str, is_postgres: bool
) -> None:
    ca, ca_file = trustme.CA(), tmp_path / "ca.pem"
    ca.cert_pem.write_to_path(str(ca_file))
    async with tls_server(ca, "127.0.0.1", is_postgres) as (port, completed):
        with pytest.raises(Exception):  # noqa: B017 - the fake server hangs up
            await connect(name, port, ca_file)
        await asyncio.wait_for(completed.wait(), 2)


@pytest.mark.parametrize("name,is_postgres", CASES)
@pytest.mark.parametrize("problem", ["untrusted_issuer", "wrong_host_name"])
async def test_invalid_certificate_is_rejected(
    tmp_path: Path, name: str, is_postgres: bool, problem: str
) -> None:
    server_ca, ca_file = trustme.CA(), tmp_path / "ca.pem"
    trusted = trustme.CA() if problem == "untrusted_issuer" else server_ca
    trusted.cert_pem.write_to_path(str(ca_file))
    host = "other.example" if problem == "wrong_host_name" else "127.0.0.1"
    async with tls_server(server_ca, host, is_postgres) as (port, _):
        with pytest.raises(FAILURES) as error:
            await connect(name, port, ca_file)
    assert "CERTIFICATE_VERIFY_FAILED" in str(error.value)


def test_remote_hosts_use_verified_tls_by_default() -> None:
    settings = make_settings(postgres_host="db.example.com", redis_host="cache.example.com")
    context = settings.postgres_ssl()
    assert isinstance(context, ssl.SSLContext)
    assert context.verify_mode is ssl.CERT_REQUIRED and context.check_hostname
    assert settings.use_redis_tls


def test_local_hosts_stay_plaintext_by_default() -> None:
    settings = make_settings()
    assert settings.postgres_ssl() is False and not settings.use_redis_tls


@pytest.mark.parametrize("name", ["postgres", "redis"])
def test_tls_cannot_be_disabled_for_a_remote_host(name: str) -> None:
    with pytest.raises(ValidationError, match="cannot be false"):
        make_settings(**{f"{name}_host": "db.example.com", f"{name}_tls": False})


def test_missing_ca_file_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(ValidationError, match="CA file not found"):
        make_settings(redis_ca_file=tmp_path / "missing.pem")


def test_redis_username_is_passed_to_the_client() -> None:
    client = create_redis(make_settings(redis_username="default"))
    assert client.connection_pool.connection_kwargs["username"] == "default"
