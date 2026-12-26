"""Settings read from TAP_* environment variables and an optional .env file."""

import ssl
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Literal, Self
from urllib.parse import urlsplit

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    StrictBool,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import URL

# The project root, so that the same .env is read from any working directory.
ENV_FILE = Path(__file__).resolve().parents[2] / ".env"

# Loopback and the Compose service names. Any other host must use TLS.
LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "postgres", "redis"})
# The only hosts a provider may be reached on without TLS.
LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
KNOWN_PROVIDERS = frozenset({"openai", "groq", "anthropic", "gemini", "mistral"})
ProviderName = Literal["openai", "groq", "anthropic", "gemini", "mistral"]
# Far above any real price, and low enough that a cost always fits the ledger's columns.
MAX_PRICE_INR_PER_MTOK = Decimal(1_000_000)


def _verified_context(ca_file: Path | None) -> ssl.SSLContext:
    """A context that checks the certificate chain and the host name."""
    return ssl.create_default_context(cafile=ca_file)


class FallbackTarget(BaseModel):
    """The model to ask another provider for, and whether it may take tool requests."""

    model_config = ConfigDict(extra="forbid")

    model: str = Field(min_length=1)
    tools: StrictBool = False


class RouteCatalogEntry(BaseModel):
    """Operator-declared capabilities and ranking data for one routable model."""

    model_config = ConfigDict(extra="forbid")

    tools: StrictBool = False
    # At most 8 decimal places, as the ledger stores them.
    input_inr_per_mtok: Decimal | None = Field(
        default=None, ge=0, le=MAX_PRICE_INR_PER_MTOK, decimal_places=8, allow_inf_nan=False
    )
    output_inr_per_mtok: Decimal | None = Field(
        default=None, ge=0, le=MAX_PRICE_INR_PER_MTOK, decimal_places=8, allow_inf_nan=False
    )
    speed_rank: int | None = Field(default=None, ge=1)
    quality_rank: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def prices_must_be_paired(self) -> Self:
        if (self.input_inr_per_mtok is None) != (self.output_inr_per_mtok is None):
            raise ValueError("input and output prices must be supplied together")
        return self


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="TAP_",
        env_file=ENV_FILE,
        env_file_encoding="utf-8-sig",  # Windows editors may add a byte order mark
        env_ignore_empty=True,
        extra="ignore",
        hide_input_in_errors=True,  # a startup error must not print secrets
    )

    environment: Literal["development", "test", "production"] = "development"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"

    postgres_host: str = "localhost"
    postgres_port: int = Field(default=5432, ge=1, le=65535)
    postgres_user: str = "tomato"
    postgres_password: SecretStr = Field(min_length=1)
    postgres_db: str = "tomato"
    postgres_tls: bool | None = None  # unset: on for every host outside LOCAL_HOSTS
    postgres_ca_file: Path | None = None  # unset: the system trust store

    redis_host: str = "localhost"
    redis_port: int = Field(default=6379, ge=1, le=65535)
    redis_username: str | None = None
    redis_password: SecretStr = Field(min_length=1)
    redis_tls: bool | None = None
    redis_ca_file: Path | None = None

    dependency_timeout_seconds: float = Field(default=2.0, gt=0, le=30)

    # Authentication. Unset: /v1 answers 503.
    api_key_pepper: SecretStr | None = Field(default=None, min_length=32)
    eval_hooks_enabled: bool = False
    eval_hooks_allow_production: bool = False

    max_request_body_bytes: int = Field(default=1_048_576, ge=1024, le=104_857_600)

    # Budgets & Rate Limiting (M3)
    default_rpm: int | None = Field(default=None, ge=1, le=1_000_000)
    rate_limit_fail_mode: Literal["open", "closed"] = "open"
    rate_limit_degraded_cap: int = Field(default=20, ge=1, le=1000)
    max_active_keys_per_team: int = Field(default=20, ge=1, le=500)
    mcp_rpm: int = Field(default=60, ge=1, le=1_000_000)
    mcp_ip_rpm: int = Field(default=120, ge=1, le=1_000_000)
    reservation_reap_interval_seconds: float = Field(default=30.0, gt=0, le=3600)
    default_max_output_tokens: int = Field(default=4096, ge=1, le=1_000_000)
    budget_reservation_ttl_seconds: int = Field(default=300, ge=30, le=86400)
    unpriced_model_policy: Literal["estimate", "block"] = "estimate"
    unpriced_fallback_input_inr_per_mtok: Decimal = Field(
        default=Decimal("500"), ge=0, le=MAX_PRICE_INR_PER_MTOK, decimal_places=8
    )
    unpriced_fallback_output_inr_per_mtok: Decimal = Field(
        default=Decimal("1500"), ge=0, le=MAX_PRICE_INR_PER_MTOK, decimal_places=8
    )

    # Cache (M4): exact cache may be enabled, semantic matching is off by default.
    cache_enabled: bool = True
    cache_semantic_enabled: bool = False
    cache_ttl_seconds: int = Field(default=3600, ge=1, le=604_800)
    cache_similarity_threshold: float = Field(default=0.92, ge=0.0, le=1.0)

    # Guardrails (M5)
    guardrails_enabled: bool = True
    guardrails_redact_pii: bool = True

    # Control plane & CORS (M8)
    cors_origins: str = ""
    trusted_proxies: str = ""
    admin_jwt_secret: SecretStr | None = Field(default=None, min_length=32)
    admin_bootstrap_token: SecretStr | None = Field(default=None, min_length=16)
    admin_bootstrap_email: str | None = None
    admin_bootstrap_password: SecretStr | None = None

    # A provider is registered when it is enabled and has both a key and models.
    openai_enabled: bool = True
    openai_api_key: SecretStr | None = None
    openai_base_url: str = "https://api.openai.com/v1"
    openai_models: str = ""  # comma-separated
    groq_enabled: bool = True
    groq_api_key: SecretStr | None = None
    groq_base_url: str = "https://api.groq.com/openai/v1"
    groq_models: str = ""
    anthropic_enabled: bool = True
    anthropic_api_key: SecretStr | None = None
    anthropic_base_url: str = "https://api.anthropic.com/v1"
    anthropic_models: str = ""
    gemini_enabled: bool = True
    gemini_api_key: SecretStr | None = None
    gemini_base_url: str = "https://generativelanguage.googleapis.com/v1beta/openai"
    gemini_models: str = ""
    mistral_enabled: bool = True
    mistral_api_key: SecretStr | None = None
    mistral_base_url: str = "https://api.mistral.ai/v1"
    mistral_models: str = ""
    default_provider: ProviderName | None = None
    default_model: str | None = None
    provider_timeout_seconds: float = Field(default=60.0, gt=0, le=600)
    # All attempts, waits and fallbacks together; a stream only up to its first chunk.
    request_deadline_seconds: float = Field(default=90.0, gt=0, le=600)
    # JSON: {requested model: {fallback provider: {"model": ..., "tools": false}}}
    fallback_models: dict[str, dict[str, FallbackTarget]] = Field(default_factory=dict)

    # Routes "auto" and unknown model names when no team or global default is set.
    routing_policy: Literal["cheapest", "fastest", "best"] | None = None
    route_catalog: dict[str, dict[str, RouteCatalogEntry]] = Field(default_factory=dict)

    @field_validator(
        "openai_base_url",
        "groq_base_url",
        "anthropic_base_url",
        "gemini_base_url",
        "mistral_base_url",
    )
    @classmethod
    def remote_providers_require_https(cls, value: str) -> str:
        try:
            parts = urlsplit(value)
            host = parts.hostname
        except ValueError:
            raise ValueError("Provider base URL is not a valid URL") from None
        secure = parts.scheme == "https" or (parts.scheme == "http" and host in LOOPBACK_HOSTS)
        if not host or not secure:
            raise ValueError("Provider base URL must use https unless the host is loopback")
        return value

    @field_validator("fallback_models")
    @classmethod
    def fallback_providers_must_be_known(
        cls, value: dict[str, dict[str, FallbackTarget]]
    ) -> dict[str, dict[str, FallbackTarget]]:
        if any(set(targets) - KNOWN_PROVIDERS for targets in value.values()):
            raise ValueError("TAP_FALLBACK_MODELS names an unknown provider")
        return value

    @field_validator("route_catalog")
    @classmethod
    def route_catalog_must_use_known_names(
        cls, value: dict[str, dict[str, RouteCatalogEntry]]
    ) -> dict[str, dict[str, RouteCatalogEntry]]:
        if set(value) - KNOWN_PROVIDERS:
            raise ValueError("TAP_ROUTE_CATALOG names an unknown provider")
        for models in value.values():
            if any(not model.strip() or model.strip().lower() == "auto" for model in models):
                raise ValueError("TAP_ROUTE_CATALOG contains an invalid or reserved model ID")
        return value

    @field_validator("postgres_ca_file", "redis_ca_file")
    @classmethod
    def ca_file_must_exist(cls, value: Path | None) -> Path | None:
        if value is not None and not value.is_file():
            raise ValueError("CA file not found")
        return value

    @model_validator(mode="after")
    def remote_hosts_require_tls(self) -> Self:
        for name, host, tls in (
            ("postgres", self.postgres_host, self.postgres_tls),
            ("redis", self.redis_host, self.redis_tls),
        ):
            if tls is False and host not in LOCAL_HOSTS:
                raise ValueError(f"TAP_{name.upper()}_TLS cannot be false for a remote host")
        return self

    @model_validator(mode="after")
    def eval_hooks_require_pepper(self) -> Self:
        if self.eval_hooks_enabled and self.api_key_pepper is None:
            raise ValueError("TAP_EVAL_HOOKS_ENABLED needs TAP_API_KEY_PEPPER")
        return self

    @model_validator(mode="after")
    def eval_hooks_in_production_need_an_opt_in(self) -> Self:
        if (
            self.eval_hooks_enabled
            and self.environment == "production"
            and not self.eval_hooks_allow_production
        ):
            raise ValueError(
                "TAP_EVAL_HOOKS_ENABLED in production needs TAP_EVAL_HOOKS_ALLOW_PRODUCTION=true"
            )
        return self

    @property
    def use_postgres_tls(self) -> bool:
        if self.postgres_tls is None:
            return self.postgres_host not in LOCAL_HOSTS
        return self.postgres_tls

    @property
    def use_redis_tls(self) -> bool:
        if self.redis_tls is None:
            return self.redis_host not in LOCAL_HOSTS
        return self.redis_tls

    def postgres_ssl(self) -> ssl.SSLContext | bool:
        return _verified_context(self.postgres_ca_file) if self.use_postgres_tls else False

    def database_url(self) -> URL:
        # Built from parts so that passwords never need URL escaping.
        return URL.create(
            "postgresql+asyncpg",
            username=self.postgres_user,
            password=self.postgres_password.get_secret_value(),
            host=self.postgres_host,
            port=self.postgres_port,
            database=self.postgres_db,
        )


@lru_cache
def get_settings() -> Settings:
    return Settings()
