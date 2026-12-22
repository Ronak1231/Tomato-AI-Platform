import pytest

from gateway.config import Settings


@pytest.fixture
def settings() -> Settings:
    """Settings for unit tests; ignores any local .env file."""
    return Settings(
        _env_file=None,
        environment="test",
        postgres_password="unit-test-only",
        redis_password="unit-test-only",
        dependency_timeout_seconds=0.2,
    )
