import json
from pathlib import Path

from gateway.config import ENV_FILE, Settings

ROOT = Path(__file__).resolve().parents[3]


def test_env_file_is_anchored_to_the_project_root() -> None:
    assert ENV_FILE == ROOT / ".env"
    assert Settings.model_config["env_file"] == ENV_FILE


def test_byte_order_mark_and_empty_values_are_handled(tmp_path: Path) -> None:
    env = tmp_path / ".env"
    env.write_text(
        "TAP_POSTGRES_PASSWORD=a\nTAP_REDIS_PASSWORD=b\nTAP_REDIS_USERNAME=\n",
        encoding="utf-8-sig",
    )
    settings = Settings(_env_file=env)
    assert settings.postgres_password.get_secret_value() == "a"
    assert settings.redis_username is None


def test_env_template_holds_no_credentials() -> None:
    for line in (ROOT / ".env.example").read_text(encoding="utf-8").splitlines():
        name, _, value = line.lstrip("# ").partition("=")
        if name.startswith("TAP_") and ("PASSWORD" in name or "KEY" in name):
            assert value == "", f"{name} must be empty in the template"


def test_compose_passes_the_routing_settings_to_the_gateway() -> None:
    text = (ROOT / "deploy" / "compose.yaml").read_text(encoding="utf-8")
    gateway = text.split("\n  gateway:\n")[1].split("\nvolumes:")[0]
    lines = [line.strip() for line in gateway.splitlines()]
    # An empty value is ignored by the gateway, so routing stays off unless it is set.
    for name in ("TAP_ROUTING_POLICY", "TAP_ROUTE_CATALOG", "TAP_FALLBACK_MODELS"):
        assert f"{name}: ${{{name}:-}}" in lines
    assert "<<: *app-environment" in lines


def test_env_template_documents_routing_and_leaves_it_off() -> None:
    lines = (ROOT / ".env.example").read_text(encoding="utf-8").splitlines()
    examples: dict[str, str] = {}
    for name in ("TAP_ROUTING_POLICY", "TAP_ROUTE_CATALOG"):
        assert not any(line.startswith(f"{name}=") for line in lines)
        found = [line for line in lines if line.startswith(f"# {name}=")]
        assert len(found) == 1
        examples[name] = found[0].partition("=")[2]

    # The documented example must be accepted by the settings.
    settings = Settings(
        _env_file=None,
        postgres_password="a",
        redis_password="b",
        routing_policy=examples["TAP_ROUTING_POLICY"],
        route_catalog=json.loads(examples["TAP_ROUTE_CATALOG"]),
    )
    assert set(settings.route_catalog) == {"openai", "groq"}
