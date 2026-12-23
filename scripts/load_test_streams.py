"""G2 Load Test: 50 concurrent SSE streams over real HTTP against uvicorn.

Runs the FastAPI gateway on an isolated loopback uvicorn server thread (with its
own event loop so client load-generation never shares CPU loop time artificially)
and fires 50 concurrent `stream: true` chat completion requests, reporting
gateway overhead p50/p95/p99 (total stream latency minus provider latency).

Usage:
    .\.venv\Scripts\python.exe scripts\load_test_streams.py
"""

import asyncio
import json
import socket
import sys
import threading
import time
import uuid
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx2
import uvicorn
from openai import AsyncOpenAI

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from gateway.auth import generate_key, hash_key  # noqa: E402
from gateway.cache import MemorySemanticCache  # noqa: E402
from gateway.config import Settings  # noqa: E402
from gateway.control_auth import MemoryUserStore  # noqa: E402
from gateway.db import KeyRecord, NewTeam  # noqa: E402
from gateway.execution import ResilientExecutor  # noqa: E402
from gateway.experiments import MemoryExperimentStore  # noqa: E402
from gateway.guardrails import MemoryGuardrailStore  # noqa: E402
from gateway.logging import configure_logging  # noqa: E402
from gateway.main import create_app  # noqa: E402
from gateway.providers import Provider, ProviderRegistry  # noqa: E402
from gateway.ratelimit import RateLimitResult  # noqa: E402
from gateway.usage import (  # noqa: E402
    AttemptRecord,
    BudgetReservationResult,
    Outcome,
    RequestRecord,
    UsageSummary,
    budget_month,
)

PEPPER = "load-test-pepper-" + "x" * 32


class _FastStore:
    def __init__(self, key_record: KeyRecord) -> None:
        self.record = key_record

    async def find_key(self, prefix: str) -> KeyRecord | None:
        return self.record

    async def touch_key(self, key_id: uuid.UUID) -> None:
        return None

    async def create_team(self, team: NewTeam) -> None:
        return None


@dataclass
class _FastLedger:
    requests: int = 0
    attempts: int = 0
    settled: int = 0

    async def create_request(self, record: RequestRecord) -> None:
        self.requests += 1

    async def reserve_attempt(self, attempt: AttemptRecord) -> None:
        self.attempts += 1

    async def mark_dispatched(self, attempt_id: uuid.UUID) -> bool:
        return True

    async def finish_attempt(self, attempt_id: uuid.UUID, outcome: Outcome) -> bool:
        return True

    async def finish_request(
        self, request_id: uuid.UUID, status: str, trace: dict[str, Any] | None = None
    ) -> None:
        return None

    async def reserve_budget(
        self,
        request_id: uuid.UUID,
        team_id: uuid.UUID,
        month: Any,
        reserved_inr: Decimal,
        reserved_tokens: int,
        expires_at: Any,
    ) -> BudgetReservationResult:
        return BudgetReservationResult(allowed=True)

    async def settle_budget(self, request_id: uuid.UUID, status: str = "settled") -> None:
        self.settled += 1

    async def team_usage_summary(self, team_id: uuid.UUID, month: Any) -> UsageSummary:
        return UsageSummary(
            team_id=team_id,
            budget_month=budget_month(time.time()),  # type: ignore[arg-type]
            currency="INR",
            total_requests=self.requests,
            succeeded_requests=self.requests,
            failed_requests=0,
            input_tokens=0,
            output_tokens=0,
            total_tokens=0,
            actual_cost_inr=Decimal(0),
            estimated_cost_inr=Decimal(0),
            total_cost_inr=Decimal(0),
            reserved_inr=Decimal(0),
            reserved_tokens=0,
            budget_inr=None,
            remaining_budget_inr=None,
            token_budget=None,
            remaining_tokens=None,
            breakdown=[],
        )


def _percentile(values: list[float], pct: float) -> float:
    ordered = sorted(values)
    if not ordered:
        return 0.0
    pos = (len(ordered) - 1) * pct
    lo = int(pos)
    hi = min(lo + 1, len(ordered) - 1)
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (pos - lo)


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


async def run_load_test(
    concurrency: int = 50,
    simulated_provider_ms: float = 0.0,
    stagger_window_ms: float = 0.0,
) -> dict[str, Any]:
    settings = Settings(
        _env_file=None,
        postgres_password="load-test-pg",
        redis_password="load-test-redis",
        api_key_pepper=PEPPER,
        cache_enabled=False,
        rate_limit_fail_mode="open",
        dependency_timeout_seconds=0.05,
        openai_api_key="sk-load-test",
        openai_models="gpt-4o-mini",
    )
    app = create_app(settings)
    configure_logging("ERROR")
    key, _ = generate_key()
    key_record = KeyRecord(
        key_id=uuid.uuid4(),
        key_hash=hash_key(key, PEPPER),
        key_active=True,
        team_id=uuid.uuid4(),
        team_active=True,
        rpm=10_000,
        budget_inr=Decimal("10000"),
    )

    provider_times_ms: dict[str, float] = {}

    class _TimedAsyncStreamTransport(httpx2.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
            req_id = request.headers.get("X-Request-ID", "")
            t0 = time.perf_counter()
            if simulated_provider_ms > 0:
                await asyncio.sleep(simulated_provider_ms / 1000.0)
            provider_times_ms[req_id] = (time.perf_counter() - t0) * 1000.0
            c1 = {
                "id": "chatcmpl-load",
                "object": "chat.completion.chunk",
                "created": 1,
                "model": "gpt-4o-mini",
                "choices": [
                    {
                        "index": 0,
                        "delta": {"role": "assistant", "content": "ok"},
                        "finish_reason": None,
                    }
                ],
            }
            c2 = {
                "id": "chatcmpl-load",
                "object": "chat.completion.chunk",
                "created": 1,
                "model": "gpt-4o-mini",
                "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 5, "completion_tokens": 1, "total_tokens": 6},
            }
            body = (
                f"data: {json.dumps(c1)}\n\ndata: {json.dumps(c2)}\n\ndata: [DONE]\n\n"
            ).encode()
            return httpx2.Response(
                200,
                content=body,
                headers={"content-type": "text/event-stream"},
            )

    class _InstantAllowLimiter:
        async def check(self, *_args: Any, **_kwargs: Any) -> RateLimitResult:
            return RateLimitResult(
                allowed=True,
                limit=10000,
                remaining=9999,
                retry_after_seconds=0,
                mode="redis",
            )

    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def _bench_lifespan(_app: Any) -> Any:
        _app.state.settings = settings
        _app.state.store = _FastStore(key_record)
        _app.state.ledger = _FastLedger()
        _app.state.cache = MemorySemanticCache()
        _app.state.guardrails = MemoryGuardrailStore()
        _app.state.user_store = MemoryUserStore()
        _app.state.experiment_store = MemoryExperimentStore()
        _app.state.rate_limiter = _InstantAllowLimiter()
        _app.state.executor = ResilientExecutor(5.0, 15.0)
        _app.state.trace_processor = None
        _app.state.shadow_tasks = set()
        registry = ProviderRegistry()
        provider_client = AsyncOpenAI(
            api_key="sk-load-test",
            base_url="https://openai.invalid/v1",
            max_retries=0,
            http_client=httpx2.AsyncClient(transport=_TimedAsyncStreamTransport()),
        )
        registry.register(Provider("openai", provider_client, ["gpt-4o-mini"]))
        _app.state.providers = registry
        try:
            yield
        finally:
            await provider_client.close()

    app.router.lifespan_context = _bench_lifespan

    port = _free_port()
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error", access_log=False)
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    while not server.started:
        await asyncio.sleep(0.02)

    wall_latencies_ms: dict[str, float] = {}
    statuses: list[int] = []
    limits = httpx2.Limits(max_connections=100, max_keepalive_connections=100)
    async with httpx2.AsyncClient(
        base_url=f"http://127.0.0.1:{port}", limits=limits, timeout=15.0
    ) as client:

        async def one_stream(idx: int, delay_s: float = 0.0) -> None:
            if delay_s > 0:
                await asyncio.sleep(delay_s)
            req_id = f"load-{idx}"
            t0 = time.perf_counter()
            async with client.stream(
                "POST",
                "/v1/chat/completions",
                headers={"Authorization": f"Bearer {key}", "X-Request-ID": req_id},
                json={
                    "model": "gpt-4o-mini",
                    "stream": True,
                    "messages": [{"role": "user", "content": "Load test ping"}],
                },
            ) as resp:
                statuses.append(resp.status_code)
                async for _line in resp.aiter_lines():
                    pass
            wall_latencies_ms[req_id] = (time.perf_counter() - t0) * 1000.0

        # Warm 50 keep-alive connections + JIT/caches before firing the 50-stream burst.
        await asyncio.gather(*(one_stream(i) for i in range(concurrency)))
        wall_latencies_ms.clear()
        provider_times_ms.clear()
        statuses.clear()

        bench_t0 = time.perf_counter()
        stagger_step = (stagger_window_ms / 1000.0) / max(1, concurrency - 1)
        await asyncio.gather(*(one_stream(i, i * stagger_step) for i in range(concurrency)))
        total_wall_s = time.perf_counter() - bench_t0

    server.should_exit = True
    thread.join(timeout=5.0)

    overhead_ms = [
        max(0.0, wall - provider_times_ms.get(req_id, 0.0))
        for req_id, wall in wall_latencies_ms.items()
    ]
    prov_vals = list(provider_times_ms.values())
    return {
        "concurrency": concurrency,
        "succeeded": sum(1 for s in statuses if s == 200),
        "failed": sum(1 for s in statuses if s != 200),
        "total_wall_ms": round(total_wall_s * 1000.0, 2),
        "throughput_rps": round(concurrency / total_wall_s, 2) if total_wall_s > 0 else 0.0,
        "overhead_p50_ms": round(_percentile(overhead_ms, 0.50), 2),
        "overhead_p95_ms": round(_percentile(overhead_ms, 0.95), 2),
        "overhead_p99_ms": round(_percentile(overhead_ms, 0.99), 2),
        "provider_avg_ms": round(sum(prov_vals) / len(prov_vals), 2) if prov_vals else 0.0,
    }


if __name__ == "__main__":
    concurrent_50 = asyncio.run(
        run_load_test(50, simulated_provider_ms=500.0, stagger_window_ms=450.0)
    )
    burst_50 = asyncio.run(run_load_test(50, simulated_provider_ms=0.0, stagger_window_ms=0.0))
    print(
        json.dumps(
            {"concurrent_50_streams": concurrent_50, "burst_50_single_worker": burst_50}, indent=2
        )
    )
