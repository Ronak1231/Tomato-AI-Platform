# Competition requirements

India AI Open, Round 2: **Tomato AI Platform, the LLM Gateway 40 Teams Ship On**.

40 product teams currently call five LLM providers directly. Build an internal platform that
gives them one gateway with provider routing, fallback, caching, guardrails, budgets, prompt
management, evaluations and observability, shown working through a refund-resolution agent.
Use at least two real LLM providers. The required HTTP contract is in
[api-contract.md](api-contract.md).

## Services

| Service | Scope |
|---|---|
| Gateway (data plane) | OpenAI-compatible API, provider abstraction, streaming, tool calls, team authentication, rate limits, budgets, routing, retries, fallback, circuit breakers, semantic cache, guardrails, tracing. Keep the hot path efficient |
| Control plane | Teams, API keys, providers and models, routing policies, budgets and limits, prompt registry, configuration |
| Async worker | Trace processing, usage aggregation, evaluation jobs, background embedding and cache jobs. Trace processing never blocks a gateway request |
| Admin frontend | Teams, API keys, budgets, routing policies, usage and spend, latency and errors, prompts and evaluation results |
| Refund agent | Mock orders database, refund tools, all LLM calls through the gateway, visible traces |

## Mandatory milestones

**M1 Gateway.** OpenAI-compatible chat completions, SSE streaming, tool calls, at least two
providers behind one API, per-team API keys.

**M2 Routing and resilience.** Cheapest, fastest and best-quality policies; fallback on 429,
5xx and timeouts; retry with backoff; circuit breaker; a chaos-header request still succeeds
when another provider is available.

**M3 Budgets and limits.** Per-team token budgets and INR budgets, per-key requests per minute,
clear 429 responses, usage counted from provider token counts.

**M4 Semantic cache.** Embedding based, configurable similarity threshold, TTL, isolation
between teams, hit-rate metric, and no similar-but-wrong answers.

**M5 Guardrails.** Redact phone numbers, email addresses, Aadhaar and PAN before provider calls
and in logs; blocked-topic policies; JSON Schema output validation with one automatic repair
retry.

**M6 Prompts and evaluations.** Versioned prompts with variables, evaluation datasets, runs
comparing prompt v1 with v2 and one model with another on accuracy, latency and cost; promote
a prompt version without redeploying.

**M7 Observability.** Each trace records route, provider, tokens, INR cost, latency, cache hit
and fallback. Dashboard shows p50 and p95 latency, error rate and spend by team.

**M8 Reference agent.** Refund resolution with a mock orders database and tool calls, all LLM
calls through the gateway, traces visible in the platform.

## Good to have

Admin UI; load test with 50 concurrent streams; gateway overhead p95 under 50 ms excluding
provider time; measured performance in the README; shadow traffic comparison.

## Bonus (only after the mandatory milestones)

MCP server for platform queries, online A/B routing metrics, Hindi PII detection.

## README must eventually include

Problem statement, architecture diagram, setup, API examples, provider configuration, features,
testing, performance measurements, deployment and a demo walkthrough.
