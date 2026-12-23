"""Deterministic, request-local ranking of operator-declared model candidates.

gateway.chat decides when this ranking applies.
"""

from collections.abc import Iterable, Mapping
from typing import Literal, Protocol, TypeVar

from gateway.config import RouteCatalogEntry

RoutingPolicy = Literal["cheapest", "fastest", "best"]


class RoutableProvider(Protocol):
    name: str
    models: list[str]


ProviderT = TypeVar("ProviderT", bound=RoutableProvider)


def rank_candidates(
    policy: RoutingPolicy,
    catalog: Mapping[str, Mapping[str, RouteCatalogEntry]],
    providers: Iterable[ProviderT],
    *,
    needs_tools: bool = False,
) -> list[tuple[ProviderT, str]]:
    """Return at most one eligible model per provider, in stable policy order.

    Missing policy data ranks after known data. Ties preserve provider registration
    order, then each provider's configured model order. Duplicate model IDs are ignored.
    Tool requests only include catalog entries explicitly declaring ``tools=True``.
    """
    if policy not in ("cheapest", "fastest", "best"):
        raise ValueError(f"Unsupported routing policy: {policy}")

    ranked: list[tuple[tuple[int, float, int, int], ProviderT, str]] = []

    for provider_index, provider in enumerate(providers):
        seen: set[str] = set()
        for model_index, model in enumerate(provider.models):
            if model in seen:
                continue
            seen.add(model)
            entry = catalog.get(provider.name, {}).get(model)
            if entry is None or (needs_tools and not entry.tools):
                continue

            if policy == "cheapest":
                input_price = entry.input_inr_per_mtok
                output_price = entry.output_inr_per_mtok
                if input_price is not None and output_price is not None:
                    known = True
                    value = float(input_price + output_price)
                else:
                    known = False
                    value = 0.0
            elif policy == "fastest":
                known = entry.speed_rank is not None
                value = float(entry.speed_rank or 0)
            elif policy == "best":
                known = entry.quality_rank is not None
                value = float(entry.quality_rank or 0)
            else:
                raise ValueError(f"Unsupported routing policy: {policy}")

            sort_key = (0 if known else 1, value, provider_index, model_index)
            ranked.append((sort_key, provider, model))

    ranked.sort(key=lambda item: item[0])

    # Keep one model per provider. ResilientExecutor resets its attempt count for each
    # candidate, while all candidates share one total attempt budget. Two models from one
    # provider could use up that budget before another provider is tried. A provider also
    # has a single circuit breaker.
    result: list[tuple[ProviderT, str]] = []
    selected: set[str] = set()
    for _, provider, model in ranked:
        if provider.name in selected:
            continue
        selected.add(provider.name)
        result.append((provider, model))
    return result
