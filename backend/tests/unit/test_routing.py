from collections.abc import Iterator, Mapping
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from gateway.config import RouteCatalogEntry, Settings
from gateway.routing import rank_candidates


def settings(**kwargs: object) -> Settings:
    return Settings(
        _env_file=None,
        postgres_password="test",
        redis_password="test",
        **kwargs,
    )


def entry(**kwargs: object) -> RouteCatalogEntry:
    return RouteCatalogEntry(**kwargs)


def providers() -> list[SimpleNamespace]:
    return [
        SimpleNamespace(name="openai", models=["o-fast", "o-cheap", "o-fast"]),
        SimpleNamespace(name="groq", models=["g-cheap", "g-best"]),
    ]


CATALOG = {
    "openai": {
        "o-fast": entry(input_inr_per_mtok=2, output_inr_per_mtok=8, speed_rank=1, quality_rank=3),
        "o-cheap": entry(input_inr_per_mtok=1, output_inr_per_mtok=1, speed_rank=4, quality_rank=4),
    },
    "groq": {
        "g-cheap": entry(
            input_inr_per_mtok=0.5,
            output_inr_per_mtok=0.5,
            speed_rank=2,
            quality_rank=2,
        ),
        "g-best": entry(input_inr_per_mtok=4, output_inr_per_mtok=4, speed_rank=3, quality_rank=1),
    },
}


@pytest.mark.parametrize(
    ("policy", "expected"),
    [
        ("cheapest", [("groq", "g-cheap"), ("openai", "o-cheap")]),
        ("fastest", [("openai", "o-fast"), ("groq", "g-cheap")]),
        ("best", [("groq", "g-best"), ("openai", "o-fast")]),
    ],
)
def test_policy_ranking(policy: str, expected: list[tuple[str, str]]) -> None:
    actual = rank_candidates(policy, CATALOG, providers())
    assert [(p.name, model) for p, model in actual] == expected


def test_missing_policy_data_ranks_last() -> None:
    catalog = {
        "openai": {"unknown": entry()},
        "groq": {"known": entry(speed_rank=2)},
    }
    items = [
        SimpleNamespace(name="openai", models=["unknown"]),
        SimpleNamespace(name="groq", models=["known"]),
    ]
    result = rank_candidates("fastest", catalog, items)
    assert [(p.name, model) for p, model in result] == [
        ("groq", "known"),
        ("openai", "unknown"),
    ]


def test_ties_preserve_provider_then_model_order() -> None:
    same = entry(speed_rank=1)
    catalog = {"openai": {"second": same, "first": same}, "groq": {"third": same}}
    items = [
        SimpleNamespace(name="openai", models=["second", "first"]),
        SimpleNamespace(name="groq", models=["third"]),
    ]
    result = rank_candidates("fastest", catalog, items)
    assert [(p.name, model) for p, model in result] == [
        ("openai", "second"),
        ("groq", "third"),
    ]


def test_only_one_model_per_provider_is_returned() -> None:
    catalog = {
        "openai": {"first": entry(speed_rank=1), "second": entry(speed_rank=2)},
        "groq": {"third": entry(speed_rank=3)},
    }
    items = [
        SimpleNamespace(name="openai", models=["second", "first"]),
        SimpleNamespace(name="groq", models=["third"]),
    ]

    result = rank_candidates("fastest", catalog, items)

    assert [(p.name, model) for p, model in result] == [
        ("openai", "first"),
        ("groq", "third"),
    ]


class LookupRecorder(Mapping[str, RouteCatalogEntry]):
    """Records which model IDs rank_candidates looks up."""

    def __init__(self, entries: Mapping[str, RouteCatalogEntry]) -> None:
        self._entries = entries
        self.lookups: list[str] = []

    def __getitem__(self, key: str) -> RouteCatalogEntry:
        self.lookups.append(key)
        return self._entries[key]

    def __iter__(self) -> Iterator[str]:
        return iter(self._entries)

    def __len__(self) -> int:
        return len(self._entries)


def test_duplicate_model_ids_are_ignored() -> None:
    models = LookupRecorder(CATALOG["openai"])
    items = [SimpleNamespace(name="openai", models=["o-fast", "o-cheap", "o-fast"])]

    result = rank_candidates("fastest", {"openai": models}, items)

    assert models.lookups == ["o-fast", "o-cheap"]
    assert [(p.name, model) for p, model in result] == [("openai", "o-fast")]


def test_tool_requests_require_explicit_capability() -> None:
    catalog = {
        "openai": {"not-tools": entry(speed_rank=1), "tools": entry(speed_rank=2, tools=True)},
        "groq": {"also-not-tools": entry(speed_rank=1)},
    }
    items = [
        SimpleNamespace(name="openai", models=["not-tools", "tools"]),
        SimpleNamespace(name="groq", models=["also-not-tools"]),
    ]
    result = rank_candidates("fastest", catalog, items, needs_tools=True)
    assert [(p.name, model) for p, model in result] == [("openai", "tools")]


def test_unlisted_models_are_ignored() -> None:
    items = [SimpleNamespace(name="openai", models=["not-in-catalog"])]
    assert rank_candidates("fastest", {}, items) == []


def test_unknown_policy_is_rejected() -> None:
    with pytest.raises(ValueError, match="Unsupported"):
        rank_candidates("random", CATALOG, providers())  # type: ignore[arg-type]


def test_catalog_defaults_and_policy_are_optional() -> None:
    configured = settings()
    assert configured.routing_policy is None
    assert configured.route_catalog == {}


def test_catalog_accepts_valid_policy_and_entries() -> None:
    configured = settings(
        routing_policy="cheapest",
        route_catalog={
            "openai": {
                "gpt-test": {
                    "tools": True,
                    "input_inr_per_mtok": 1.25,
                    "output_inr_per_mtok": 2.5,
                    "speed_rank": 2,
                    "quality_rank": 1,
                }
            }
        },
    )
    assert configured.routing_policy == "cheapest"
    assert configured.route_catalog["openai"]["gpt-test"].tools is True


@pytest.mark.parametrize("provider", ["cohere", "unknown"])
def test_unknown_catalog_provider_is_rejected(provider: str) -> None:
    with pytest.raises(ValidationError):
        settings(route_catalog={provider: {"model-x": {}}})


@pytest.mark.parametrize("model", ["", "auto", "AUTO", " Auto "])
def test_invalid_or_reserved_model_id_is_rejected(model: str) -> None:
    with pytest.raises(ValidationError):
        settings(route_catalog={"openai": {model: {}}})


def test_partial_price_pair_is_rejected() -> None:
    with pytest.raises(ValidationError):
        settings(route_catalog={"openai": {"model-x": {"input_inr_per_mtok": 1.0}}})


@pytest.mark.parametrize("value", [-1, float("inf"), float("nan")])
def test_invalid_price_is_rejected(value: float) -> None:
    with pytest.raises(ValidationError):
        settings(
            route_catalog={
                "openai": {
                    "model-x": {
                        "input_inr_per_mtok": value,
                        "output_inr_per_mtok": 1.0,
                    }
                }
            }
        )


@pytest.mark.parametrize("field", ["speed_rank", "quality_rank"])
@pytest.mark.parametrize("value", [0, -1])
def test_invalid_rank_is_rejected(field: str, value: int) -> None:
    with pytest.raises(ValidationError):
        settings(route_catalog={"openai": {"model-x": {field: value}}})


def test_extra_catalog_fields_are_rejected() -> None:
    with pytest.raises(ValidationError):
        settings(route_catalog={"openai": {"model-x": {"surprise": True}}})


def test_tools_must_be_boolean() -> None:
    with pytest.raises(ValidationError):
        settings(route_catalog={"openai": {"model-x": {"tools": "yes"}}})
