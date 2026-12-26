# Tomato AI Platform — Phase 1 Verification Gate Report (`SEC-01` to `SEC-04`)

**Verification Date:** 2026-12-26  
**Code Verified:** Working tree diff atop `HEAD` `e02948d` (`main`) against backups in `sec-phase1-pre/`.  
**Scope:** Independent code review, regression-test audit, Render/Redis/PostgreSQL behavioral verification, and isolated local Docker integration testing. No new security features, cloud config edits, schema changes, or Git commits/pushes were performed.

---

## 1. Executive Verdict

**Safe to close Phase 1 (`SEC-01`–`SEC-04`)?** **Conditionally YES (Primary Vulnerabilities Closed; 3 Residual Hardening Gaps Noted).**

All four P1 vulnerabilities from Phase 1 are materially mitigated, Ruff + Mypy pass cleanly, `476` backend unit tests (`+9` new regression tests) pass with zero regressions, and `43` PostgreSQL (`pgvector`) + Redis integration tests pass against the isolated Docker stack (`2` TLS-certificate tests skipped because `compose.test.yaml` runs without TLS). However, independent verification uncovered **three concrete edge cases** (Render/Cloudflare public edge IP in `X-Forwarded-For`, unthrottled invalid-auth flood on `POST /mcp`, and a `READ COMMITTED` race window on `max_active_keys_per_team` without `FOR UPDATE`) that should be reviewed before final production launch.

---

## 2. Finding-by-Finding Verification

### SEC-01 — JWT Revocation Enforcement (`mcp_server.py`, `control_auth.py`)
- **Original Weakness:** `_authenticate_mcp` discarded the return value of `_check_jti_revoked`, and `_check_jti_revoked` returned `False` immediately whenever Redis returned `None`, ignoring PostgreSQL `revoked_tokens`.
- **Verified Implementation ([mcp_server.py](file:///c:/Users/Admin/Documents/BackUp/Projects/tomato-ai-platform/backend/gateway/mcp_server.py#L473-L476), [control_auth.py](file:///c:/Users/Admin/Documents/BackUp/Projects/tomato-ai-platform/backend/gateway/control_auth.py#L510-L537)):**
  - `_authenticate_mcp` now inspects `_check_jti_revoked(request, payload.get("jti"))` and raises `401 token_revoked` when `True`.
  - `_check_jti_revoked`:
    1. Fails closed (`return True`) if `jti_raw` is missing/empty or invalid UUID.
    2. Checks `redis.get(f"tap:revoked:{jti}")`; if truthy, returns `True` immediately without querying PostgreSQL.
    3. On Redis `None` or Redis exception, queries `await _user_store(request).is_token_revoked(jti)`.
    4. If the backing revocation store raises an exception, logs `revocation_store_unavailable` and raises `503 revocation_check_unavailable` (fails closed).
- **Task 3 Verification (Redis & PostgreSQL Failures):**
  - Redis down + PG healthy: falls through to PG `revoked_tokens` (`401` if revoked, `200` if active).
  - Redis miss (`None`) + PG has revoked `jti`: caught by PG fallback (`401`).
  - Redis up (`None` or down) + PG down: raises `503 revocation_check_unavailable` on both `/api/auth/me` and `POST /mcp` (fails closed).
  - **Minor edge noted:** `logout` ([control_auth.py](file:///c:/Users/Admin/Documents/BackUp/Projects/tomato-ai-platform/backend/gateway/control_auth.py#L720-L735)) writes PostgreSQL first (`await _user_store(request).revoke_token(...)`) and treats Redis write errors as non-fatal (`redis_token_revoke_failed`), which is now safe because `_check_jti_revoked` checks PostgreSQL on Redis miss. Wait: if PostgreSQL itself fails during `logout`, `logout` returns `500`, so the caller knows revocation failed.
- **Status:** **Verified Closed.**

### SEC-02 — Revoked API Key Evaluation Access (`prompts.py`)
- **Original Weakness:** `POST /admin/v1/evaluations/runs` queried `api_keys` ordered by `is_active.desc()`, selecting a revoked key (`is_active=False`) when no active keys existed.
- **Verified Implementation ([prompts.py](file:///c:/Users/Admin/Documents/BackUp/Projects/tomato-ai-platform/backend/gateway/prompts.py#L699-L725)):**
  - Filters `api_keys.c.team_id == eval_team_id, api_keys.c.is_active.is_(True)` ordered by `created_at.desc()`.
  - Raises `403 active_team_key_required` if `key_row is None or not bool(key_row["is_active"])`.
  - Team ownership (`resolve_team_scope`), dataset/prompt team checks, and inactive team checks (`403 team_inactive`) remain enforced.
  - Confirmed via repo-wide search of `eval_runs` and `run_evaluation`: no alternate route triggers evaluation runs; `/v1/*`, `/mcp` (`tap_`), and `/admin/v1/refund-agent/resolve` all invoke `authenticate()` / check `key_active`.
- **Status:** **Verified Closed.**

### SEC-03 — Trusted Client IP & Auth Throttling (`control_auth.py`, `config.py`)
- **Original Weakness:** `_client_ip` blindly accepted the leftmost `X-Forwarded-For` value regardless of peer identity.
- **Verified Implementation ([control_auth.py](file:///c:/Users/Admin/Documents/BackUp/Projects/tomato-ai-platform/backend/gateway/control_auth.py#L574-L633), [config.py](file:///c:/Users/Admin/Documents/BackUp/Projects/tomato-ai-platform/backend/gateway/config.py#L138)):**
  - Added `Settings.trusted_proxies` (`TAP_TRUSTED_PROXIES`). Outside `production`, untrusted by default (`[]`). In `production` when unset, defaults to `_RENDER_PRIVATE_PROXY_CIDRS` (`127.0.0.0/8,::1/128,10.0.0.0/8,100.64.0.0/10,172.16.0.0/12,192.168.0.0/16`).
  - Direct/untrusted peers ignore `X-Forwarded-For` completely (`return peer[:64]`).
  - Trusted peers walk `X-Forwarded-For` right-to-left skipping trusted networks/valid IPs, returning the first untrusted IP.
- **Task 4 Verification (Render Proxy Evidence & Caveat Found):**
  - Based on Render documentation, traffic arrives via **Cloudflare edge** + Render internal load balancers before reaching the container, setting `X-Forwarded-For: <visitor_ip>, <cloudflare_edge_ip>` (and setting `True-Client-IP` / `CF-Connecting-IP`).
  - **Security holds:** Attackers **cannot** spoof `X-Forwarded-For` to bypass login/bootstrap limits behind Render, because Render/Cloudflare append non-spoofable IPs on the right (`_client_ip` ignores leftmost injected headers).
  - **Operational Caveat Found:** Because `<cloudflare_edge_ip>` is a **public Cloudflare edge IP** (not inside RFC1918/CGNAT `_RENDER_PRIVATE_PROXY_CIDRS`), the right-to-left walk stops at `<cloudflare_edge_ip>` when `TAP_TRUSTED_PROXIES` leaves Cloudflare edge CIDRs out. That prevents spoofing bypasses, **but** distinct visitors hitting the same Cloudflare PoP IP could share a `login_ip` bucket unless `TAP_TRUSTED_PROXIES` includes Cloudflare proxy CIDRs (or `True-Client-IP`/`CF-Connecting-IP` is read only when `peer` is a verified Render proxy).
- **Status:** **Security Closed (Spoofing Prevented); Operational Cloudflare-CIDR Refinement Recommended.**

### SEC-04 — Team-Level Rate Limiting, Key Cap & MCP Rate Limiting (`ratelimit.py`, `admin.py`, `mcp_server.py`)
- **Original Weakness:** Rate limits keyed only by `key:{key_id}`, unlimited key creation multiplied team RPM, and `POST /mcp` had no rate limiting.
- **Verified Implementation:**
  - `enforce_rate_limit` ([ratelimit.py](file:///c:/Users/Admin/Documents/BackUp/Projects/tomato-ai-platform/backend/gateway/ratelimit.py#L250-L280)) checks `team:{team_id}` (or `{scope}:team:{team_id}`) **first**, then `key:{key_id}` (or `{scope}:{key_id}`), returning `min(team_res.remaining, key_res.remaining)`.
  - `create_team_key` ([admin.py](file:///c:/Users/Admin/Documents/BackUp/Projects/tomato-ai-platform/backend/gateway/admin.py#L430-L490)) throttles key creation per team (`key_create:{team_id}`), blocks inactive teams (`403`), and checks active key count against `max_active_keys_per_team` (default `20`, `429`).
  - `mcp_http_endpoint` ([mcp_server.py](file:///c:/Users/Admin/Documents/BackUp/Projects/tomato-ai-platform/backend/gateway/mcp_server.py#L485-L538)) enforces `enforce_named_rate_limit` (`mcp:team:{team_id}` / `mcp:actor:{actor}`).
  - `RedisRateLimiter.is_blocked` uses atomic `_IS_BLOCKED_LUA` and respects `fail_mode="closed"` (`503`); `MemoryRateLimiter` deletes empty expired buckets.
- **Task 5, 6, 7 & 8 Verification Findings:**
  - **Task 5 (Concurrent team & key limits):** Under Redis Lua (`_SLIDING_WINDOW_LUA`), each bucket check is atomic. Checking `team` before `key` ensures denied team requests do not consume the key's window. Under a simultaneous burst around window boundary, `team` and `key` timestamps can differ by ~1ms (harmless: stricter limit governs).
  - **Task 6 (MCP authenticated vs unauthenticated):** **Gap found for unauthenticated requests:** `mcp_http_endpoint` calls `await _authenticate_mcp(request)` **before** `enforce_named_rate_limit`. Authenticated `JWT` and `tap_` callers are rate-limited (`429`), whereas **unauthenticated callers** (`401`) trigger HMAC JWT decoding / `find_by_id` or `find_key` DB lookups without an IP-based rate limit on `/mcp`.
  - **Task 7 (Redis outage `open` vs `closed`):**
    - `TAP_RATE_LIMIT_FAIL_MODE=open`: endpoints passing `fail_policy="degraded_local"` (gateway chat, embeddings, evals, `/mcp`, `/login`, `/bootstrap`, `create_team_key`) switch to per-worker `MemoryRateLimiter` capped at `min(limit, rate_limit_degraded_cap=20)`—never unrestricted—while `fail_policy="open"` stays `fail_open`. Login `is_blocked()` reads the same `_emergency` store (`em:...`), staying consistent during Redis downtime.
    - `TAP_RATE_LIMIT_FAIL_MODE=closed`: both `check()` and `is_blocked()` raise `503 rate_limiter_unavailable` across protected endpoints and login.
  - **Task 8 (`create_team_key` concurrency):** **Race gap found:** `create_team_key` ([admin.py](file:///c:/Users/Admin/Documents/BackUp/Projects/tomato-ai-platform/backend/gateway/admin.py#L446-L484)) reads `teams` and `COUNT(*) FROM api_keys` without `.with_for_update()` on the `teams` row. Under PostgreSQL `READ COMMITTED`, concurrent `POST /teams/{id}/keys` requests arriving when `active_keys == max - 1` can simultaneously pass `active_keys < max` and exceed `max_active_keys_per_team` (bounded at most by the `key_create:{team_id}` rate limit and still unable to bypass team-level RPM enforcement in `ratelimit.py`).
- **Status:** **Primary Risk Closed (Team RPM cannot be multiplied); 2 Non-Critical Edge Gaps Noted (Key-Cap `FOR UPDATE` Lock & Unauthenticated `/mcp` IP Limit).**

---

## 3. Quality Assessment of the 9 Regression Tests (`test_security_phase1.py`)

| Test | Assessment | Evidence & Gaps |
|---|---|---|
| `test_sec01_mcp_and_control_plane_enforce_jwt_revocation` | **Genuine** | Proves revoked JWT fails with `401` on `/mcp`, verifies `db_checks == 0` when Redis hits, and proves clearing Redis falls through to store (`db_checks == 2`). Uses `_FakeSharedRedis` + `MemoryUserStore` rather than live PG. |
| `test_sec01_revocation_check_fails_closed_when_stores_unavailable` | **Genuine** | Simulates both Redis failure and store failure (`ConnectionError`) and proves `503 revocation_check_unavailable` on `/api/auth/me` and `/mcp`. |
| `test_sec02_evaluation_requires_active_team_api_key_and_rejects_revoked` | **Mostly Genuine (FakeConn caveat)** | Tests revoked key (`is_active=False`), missing key (`[]`), cross-team `team_id`, and active key. Uses `FakeConn` returning filtered key rows; live SQL `WHERE api_keys.is_active IS true` should also be covered by integration tests. |
| `test_sec03_client_ip_trusted_proxy_right_to_left_and_direct_spoof_resistance` | **Genuine** | Directly validates untrusted peer (`203.0.113.5`), non-prod empty trusted proxy, and multi-hop `X-Forwarded-For` (`"1.2.3.4, 5.6.7.8, 198.51.100.42, 100.64.0.9"`). Note caveat above if Cloudflare adds a public IP hop on Render. |
| `test_sec03_spoofed_xff_cannot_bypass_login_lockout_or_bootstrap_throttling` | **Genuine** | Sends rotating `X-Forwarded-For` values to both `/api/auth/login` (5 fails -> `429`) and `/api/auth/bootstrap` (10 fails -> `429`) and confirms lockout still trips. |
| `test_sec04_multiple_team_keys_cannot_multiply_rpm_and_workers_share_redis_quota` | **Genuine** | Creates 2 active keys for the same team (`rpm=3`), alternates across 2 separate `RedisRateLimiter` instances backed by `_FakeSharedRedis`, and confirms 4th request returns `429`. |
| `test_sec04_create_team_key_enforces_active_key_cap` | **Partial** | Proves `429 api_key_limit_reached` when `count == max`, using a mocked `FakeEngine` returning count `2`—does not test concurrent SQL insertion races. |
| `test_sec04_mcp_endpoint_enforces_rate_limit_for_jwt_and_api_key` | **Genuine (Authenticated only)** | Verifies `429` + `Retry-After` on `POST /mcp` for both JWT and `tap_` keys; does not test unauthenticated `/mcp` flood throttling. |
| `test_sec04_is_blocked_respects_fail_mode_closed` | **Genuine** | Proves `BrokenRedis` with `fail_mode="closed"` raises HTTP `503` on `is_blocked`. |

---

## 4. Local Integration & Regression Test Results

Executed cleanly after all Phase 1 edits against an isolated WSL2 Docker stack (`deploy/compose.test.yaml`: `pgvector/pgvector:pg16` on `127.0.0.1:55432` and `redis:7-alpine` on `127.0.0.1:56379`, with `TAP_TEST_DISPOSABLE=1`), then torn down (`docker compose ... down -v`):

| Check | Result | Notes |
|---|---|---|
| `python -m ruff check .` | **Passed** | `0` issues |
| `python -m ruff format --check .` | **Passed** | `75 files already formatted` |
| `python -m mypy` | **Passed** | `Success: no issues found in 31 source files` |
| `python -m pytest -q` (Unit) | **476 passed, 45 deselected** | `+9` tests over baseline (`467`), `0` failures (`127.02s`) |
| `python -m pytest -q -m integration` | **43 passed, 2 skipped, 476 deselected** | `72.72s` against live PostgreSQL + pgvector + Redis |
| `-rs` Skipped Integration Details | 2 expected skips | `tests/integration/test_stack.py:72`: `postgres is not using TLS` and `redis is not using TLS` (local throwaway containers use `TLS=false`) |

---

## 5. Remaining Risks & Follow-Up Recommendations

1. **Render Cloudflare Edge IP Hop in `_client_ip` (`SEC-03`):** Document `TAP_TRUSTED_PROXIES` with Cloudflare proxy CIDRs (or add trusted-proxy `True-Client-IP` / `CF-Connecting-IP` handling) if shared Cloudflare PoP rate-limit collisions occur under Render production traffic.
2. **Pre-Auth IP Rate Limit on `POST /mcp` (`SEC-04`):** Add `_enforce_auth_rate_limit(request, f"mcp_anon:{_client_ip(request)}", ...)` or apply `_client_ip` throttling before `_authenticate_mcp` DB lookups if `/mcp` faces unauthenticated floods.
3. **Atomic Key-Creation Lock (`SEC-04`):** Add `.with_for_update()` on the `teams` select inside `create_team_key` ([admin.py](file:///c:/Users/Admin/Documents/BackUp/Projects/tomato-ai-platform/backend/gateway/admin.py#L450)) so concurrent `POST /admin/v1/teams/{id}/keys` transactions serialize strictly on PostgreSQL `max_active_keys_per_team`.
4. **Phase 2+ Findings Remain Open:** `SEC-05` through `SEC-15` in [FINAL_SECURITY_REMEDIATION_PLAN.md](file:///c:/Users/Admin/Documents/BackUp/Projects/tomato-ai-platform/docs/FINAL_SECURITY_REMEDIATION_PLAN.md) remain unfixed pending approval.

---

## 6. Closure Determination

Phase 1 (`SEC-01`–`SEC-04`) **meets the verification bar to close** at the unit and isolated PostgreSQL+Redis integration levels. Recommend either folding the three lightweight hardenings above (`teams` `.with_for_update()` in `create_team_key`, Cloudflare/Render IP refinement, and pre-auth `/mcp` throttling) into Phase 2's queue or approving Phase 2 directly.
