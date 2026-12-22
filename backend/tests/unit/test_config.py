import pytest
from pydantic import ValidationError

from gateway.config import Settings


@pytest.fixture(autouse=True)
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    import os

    for name in list(os.environ):
        if name.startswith("TAP_"):
            monkeypatch.delenv(name)


def test_passwords_are_required() -> None:
    with pytest.raises(ValidationError) as error:
        Settings(_env_file=None)
    missing = {item["loc"][0] for item in error.value.errors()}
    assert missing == {"postgres_password", "redis_password"}


def test_empty_password_is_rejected() -> None:
    with pytest.raises(ValidationError):
        Settings(_env_file=None, postgres_password="", redis_password="x")


def test_reads_prefixed_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TAP_POSTGRES_PASSWORD", "a")
    monkeypatch.setenv("TAP_REDIS_PASSWORD", "b")
    monkeypatch.setenv("TAP_POSTGRES_PORT", "6000")
    assert Settings(_env_file=None).postgres_port == 6000


def test_secrets_are_masked_and_special_characters_survive() -> None:
    settings = Settings(_env_file=None, postgres_password="p@ss:/word", redis_password="hidden")
    assert "p@ss" not in repr(settings)
    assert "hidden" not in repr(settings)
    assert "p@ss" not in str(settings.database_url())
    assert settings.database_url().password == "p@ss:/word"
