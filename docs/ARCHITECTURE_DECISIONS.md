# Architecture decisions

| Decision | Reason |
|---|---|
| Routing precedence: listed model, team default, team policy, global default, global policy | Approved; keeps current behaviour for existing teams |
| A team has a default or a routing policy, never both | Approved; a policy behind a default would never run |
| Routing policy belongs to the team | The contract says so; key rotation must not change routing |
| Chaos cases are solved with explicit TAP_FALLBACK_MODELS | Approved; no new automatic cross-provider routing |
| Body limit is our own middleware, 1 MiB by default | The built-in FastAPI limit answers a declared oversize in plain text. 1 MiB excludes large inline images |
| Recording key use is best-effort | Bookkeeping must not reject a verified key |
| Evaluation hooks in production need an opt-in, plus 10 teams a minute per process | Approved opt-in. The limit of 10 is a default chosen here, change if graders need more |
| API key expiry is deferred | Approved |
