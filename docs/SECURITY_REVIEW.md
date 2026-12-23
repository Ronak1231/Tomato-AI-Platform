# Security review

"Changed" means the code is edited; the project test suite has not yet been run on it.

| Finding | State |
|---|---|
| A failed last_used_at write returned 503 | Changed |
| Unlimited request body | Changed |
| Provider URL could be remote http | Changed |
| Evaluation hooks usable in production by one flag | Changed: opt-in and creation limit. Callers are still unauthenticated |
| Migration container received provider keys and pepper | Changed |
| Integration tests could migrate the database in .env | Changed: guard requires the disposable stack |
| Startup validation errors could print input values | Changed |
| Request body is read before authentication | Accepted; bounded by the body limit |
| Any active key can send the chaos header | Accepted; matches the contract |
| TAP_ENVIRONMENT defaults to development | Open: set it on every deployment |
| No key expiry or rotation | Deferred |
| Provider cooldown and breaker shared across teams | Open |
| No rate limits or budgets | Open (M3) |

Not yet scanned: Git history, tomato-ai-platform.zip, logs/.
