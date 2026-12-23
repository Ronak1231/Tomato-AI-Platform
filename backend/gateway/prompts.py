"""M7 Prompt Registry and Evaluations: versioned prompts, publish/rollback, datasets, runs."""

import re
import time
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated, Any

import sqlalchemy as sa
from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncEngine

from gateway.control_auth import UserRecord, UserStore, require_user, resolve_team_scope
from gateway.db import metadata
from gateway.errors import ApiError
from gateway.execution import ResilientExecutor
from gateway.providers import ProviderRegistry
from gateway.usage import price_for, read_usage

prompts_table = sa.Table(
    "prompts",
    metadata,
    sa.Column("id", sa.Uuid, primary_key=True),
    sa.Column("name", sa.String(120), nullable=False),
    sa.Column("slug", sa.String(120), nullable=False, unique=True),
    sa.Column("team_id", sa.Uuid, sa.ForeignKey("teams.id", ondelete="CASCADE"), nullable=True),
    sa.Column("description", sa.Text, nullable=False, server_default=""),
    sa.Column("published_version", sa.Integer),
    sa.Column("created_by", sa.Uuid, sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
    sa.Column(
        "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
    ),
    sa.Column(
        "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
    ),
)

prompt_versions = sa.Table(
    "prompt_versions",
    metadata,
    sa.Column("id", sa.Uuid, primary_key=True),
    sa.Column(
        "prompt_id", sa.Uuid, sa.ForeignKey("prompts.id", ondelete="CASCADE"), nullable=False
    ),
    sa.Column("version", sa.Integer, nullable=False),
    sa.Column("template", sa.Text, nullable=False),
    sa.Column("system_prompt", sa.Text),
    sa.Column("variables", JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")),
    sa.Column("model", sa.String(200)),
    sa.Column("metadata", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
    sa.Column("created_by", sa.Uuid, sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
    sa.Column(
        "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
    ),
)

eval_datasets = sa.Table(
    "eval_datasets",
    metadata,
    sa.Column("id", sa.Uuid, primary_key=True),
    sa.Column("name", sa.String(200), nullable=False),
    sa.Column("description", sa.Text, nullable=False, server_default=""),
    sa.Column("team_id", sa.Uuid, sa.ForeignKey("teams.id", ondelete="CASCADE"), nullable=True),
    sa.Column("items", JSONB, nullable=False),
    sa.Column(
        "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
    ),
)

eval_runs = sa.Table(
    "eval_runs",
    metadata,
    sa.Column("id", sa.Uuid, primary_key=True),
    sa.Column(
        "dataset_id",
        sa.Uuid,
        sa.ForeignKey("eval_datasets.id", ondelete="CASCADE"),
        nullable=False,
    ),
    sa.Column("name", sa.String(200), nullable=False),
    sa.Column("status", sa.String(32), nullable=False, server_default="running"),
    sa.Column(
        "prompt_id", sa.Uuid, sa.ForeignKey("prompts.id", ondelete="SET NULL"), nullable=True
    ),
    sa.Column("prompt_version", sa.Integer),
    sa.Column("models", JSONB, nullable=False),
    sa.Column("summary", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
    sa.Column("created_by", sa.Uuid, sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
    sa.Column(
        "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
    ),
    sa.Column("completed_at", sa.DateTime(timezone=True)),
)

eval_results = sa.Table(
    "eval_results",
    metadata,
    sa.Column("id", sa.Uuid, primary_key=True),
    sa.Column("run_id", sa.Uuid, sa.ForeignKey("eval_runs.id", ondelete="CASCADE"), nullable=False),
    sa.Column("item_index", sa.Integer, nullable=False),
    sa.Column("model", sa.String(200), nullable=False),
    sa.Column("prompt_version", sa.Integer),
    sa.Column("output_text", sa.Text),
    sa.Column("expected_text", sa.Text),
    sa.Column("passed", sa.Boolean, nullable=False),
    sa.Column("score", sa.Float, nullable=False),
    sa.Column("latency_ms", sa.Float, nullable=False),
    sa.Column("cost_inr", sa.Numeric(20, 10)),
    sa.Column("tokens", sa.Integer),
    sa.Column("error", sa.Text),
    sa.Column(
        "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
    ),
)

_VAR_RE = re.compile(r"\{\{\s*([A-Za-z0-9_.-]+)\s*\}\}")


def extract_variables(template: str, system_prompt: str | None = None) -> list[str]:
    text = f"{system_prompt or ''}\n{template}"
    return sorted(set(_VAR_RE.findall(text)))


def render_template(template: str, variables: dict[str, Any]) -> str:
    def _replace(match: re.Match[str]) -> str:
        name = match.group(1)
        return str(variables[name]) if name in variables else match.group(0)

    return _VAR_RE.sub(_replace, template)


def score_output(output: str | None, expected: str | None) -> tuple[bool, float]:
    if not expected:
        ok = bool(output and output.strip())
        return ok, 1.0 if ok else 0.0
    actual = (output or "").strip().lower()
    exp = expected.strip().lower()
    if actual == exp or exp in actual:
        return True, 1.0
    exp_words = set(re.findall(r"[a-z0-9]+", exp))
    act_words = set(re.findall(r"[a-z0-9]+", actual))
    if not exp_words:
        return False, 0.0
    overlap = len(exp_words & act_words) / len(exp_words)
    return overlap >= 0.7, round(overlap, 3)


router = APIRouter(prefix="/admin/v1", tags=["prompts-and-evals"])


class CreatePromptRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=120)
    slug: str = Field(min_length=1, max_length=120, pattern=r"^[a-z0-9-]+$")
    description: str = Field(default="", max_length=1000)
    team_id: uuid.UUID | None = None
    template: str = Field(min_length=1)
    system_prompt: str | None = None
    model: str | None = Field(default=None, max_length=200)
    metadata: dict[str, Any] = Field(default_factory=dict)
    publish: bool = True


class CreatePromptVersionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    template: str = Field(min_length=1)
    system_prompt: str | None = None
    model: str | None = Field(default=None, max_length=200)
    metadata: dict[str, Any] = Field(default_factory=dict)
    publish: bool = False


class PublishPromptRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: int = Field(ge=1)


class EvalDatasetItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    input: str = Field(min_length=1)
    variables: dict[str, Any] = Field(default_factory=dict)
    expected: str | None = None


class CreateDatasetRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=1000)
    team_id: uuid.UUID | None = None
    items: list[EvalDatasetItem] = Field(min_length=1, max_length=200)


class CreateEvalRunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    dataset_id: uuid.UUID
    name: str = Field(min_length=1, max_length=200)
    prompt_id: uuid.UUID | None = None
    prompt_versions: list[int] = Field(default_factory=list)
    models: list[str] = Field(min_length=1, max_length=10)


def _engine(request: Request) -> AsyncEngine:
    return request.app.state.engine  # type: ignore[no-any-return]


def _user_store(request: Request) -> UserStore:
    return request.app.state.user_store  # type: ignore[no-any-return]


@router.get("/prompts")
async def list_prompts(
    request: Request,
    user: Annotated[UserRecord, Depends(require_user)],
    team_id: Annotated[uuid.UUID | None, Query()] = None,
) -> list[dict[str, Any]]:
    scoped_team = resolve_team_scope(user, team_id)
    filters: list[Any] = []
    if scoped_team is not None:
        filters.append(
            sa.or_(prompts_table.c.team_id == scoped_team, prompts_table.c.team_id.is_(None))
        )
    async with _engine(request).connect() as conn:
        rows = (
            (
                await conn.execute(
                    sa.select(prompts_table)
                    .where(*filters)
                    .order_by(prompts_table.c.updated_at.desc())
                )
            )
            .mappings()
            .all()
        )
        ver_rows = (
            (
                await conn.execute(
                    sa.select(
                        prompt_versions.c.prompt_id,
                        sa.func.count().label("version_count"),
                    ).group_by(prompt_versions.c.prompt_id)
                )
            )
            .mappings()
            .all()
        )
    counts = {r["prompt_id"]: int(r["version_count"]) for r in ver_rows}
    return [
        {
            "id": str(r["id"]),
            "name": r["name"],
            "slug": r["slug"],
            "team_id": str(r["team_id"]) if r["team_id"] else None,
            "description": r["description"],
            "published_version": r["published_version"],
            "version_count": counts.get(r["id"], 0),
            "created_at": r["created_at"].isoformat(),
            "updated_at": r["updated_at"].isoformat(),
        }
        for r in rows
    ]


@router.post("/prompts", status_code=201)
async def create_prompt(
    request: Request,
    body: CreatePromptRequest,
    user: Annotated[UserRecord, Depends(require_user)],
) -> dict[str, Any]:
    team_id = resolve_team_scope(user, body.team_id) if user.role != "admin" else body.team_id
    pid = uuid.uuid4()
    vid = uuid.uuid4()
    variables = extract_variables(body.template, body.system_prompt)
    published_version = 1 if body.publish else None
    async with _engine(request).begin() as conn:
        existing = await conn.scalar(
            sa.select(prompts_table.c.id).where(prompts_table.c.slug == body.slug)
        )
        if existing is not None:
            raise ApiError(409, "prompt_exists", "A prompt with this slug already exists.")
        await conn.execute(
            prompts_table.insert().values(
                id=pid,
                name=body.name,
                slug=body.slug,
                team_id=team_id,
                description=body.description,
                published_version=published_version,
                created_by=user.id,
            )
        )
        await conn.execute(
            prompt_versions.insert().values(
                id=vid,
                prompt_id=pid,
                version=1,
                template=body.template,
                system_prompt=body.system_prompt,
                variables=variables,
                model=body.model,
                metadata=body.metadata,
                created_by=user.id,
            )
        )
    await _user_store(request).write_audit(
        user, "prompt.create", "prompt", str(pid), {"slug": body.slug, "version": 1}
    )
    return {
        "id": str(pid),
        "name": body.name,
        "slug": body.slug,
        "published_version": published_version,
        "version": 1,
        "variables": variables,
    }


@router.get("/prompts/{prompt_id}")
async def get_prompt(
    prompt_id: uuid.UUID,
    request: Request,
    user: Annotated[UserRecord, Depends(require_user)],
) -> dict[str, Any]:
    async with _engine(request).connect() as conn:
        prompt = (
            (await conn.execute(sa.select(prompts_table).where(prompts_table.c.id == prompt_id)))
            .mappings()
            .one_or_none()
        )
        if prompt is None:
            raise ApiError(404, "prompt_not_found", "Prompt not found.")
        if prompt["team_id"] is not None:
            resolve_team_scope(user, prompt["team_id"])
        versions = (
            (
                await conn.execute(
                    sa.select(prompt_versions)
                    .where(prompt_versions.c.prompt_id == prompt_id)
                    .order_by(prompt_versions.c.version.desc())
                )
            )
            .mappings()
            .all()
        )
    return {
        "id": str(prompt["id"]),
        "name": prompt["name"],
        "slug": prompt["slug"],
        "team_id": str(prompt["team_id"]) if prompt["team_id"] else None,
        "description": prompt["description"],
        "published_version": prompt["published_version"],
        "created_at": prompt["created_at"].isoformat(),
        "updated_at": prompt["updated_at"].isoformat(),
        "versions": [
            {
                "id": str(v["id"]),
                "version": v["version"],
                "template": v["template"],
                "system_prompt": v["system_prompt"],
                "variables": v["variables"],
                "model": v["model"],
                "metadata": v["metadata"],
                "created_at": v["created_at"].isoformat(),
            }
            for v in versions
        ],
    }


@router.post("/prompts/{prompt_id}/versions", status_code=201)
async def create_prompt_version(
    prompt_id: uuid.UUID,
    body: CreatePromptVersionRequest,
    request: Request,
    user: Annotated[UserRecord, Depends(require_user)],
) -> dict[str, Any]:
    variables = extract_variables(body.template, body.system_prompt)
    async with _engine(request).begin() as conn:
        prompt = (
            (await conn.execute(sa.select(prompts_table).where(prompts_table.c.id == prompt_id)))
            .mappings()
            .one_or_none()
        )
        if prompt is None:
            raise ApiError(404, "prompt_not_found", "Prompt not found.")
        if prompt["team_id"] is not None:
            resolve_team_scope(user, prompt["team_id"])
        latest = int(
            (
                await conn.scalar(
                    sa.select(sa.func.coalesce(sa.func.max(prompt_versions.c.version), 0)).where(
                        prompt_versions.c.prompt_id == prompt_id
                    )
                )
            )
            or 0
        )
        next_ver = latest + 1
        vid = uuid.uuid4()
        await conn.execute(
            prompt_versions.insert().values(
                id=vid,
                prompt_id=prompt_id,
                version=next_ver,
                template=body.template,
                system_prompt=body.system_prompt,
                variables=variables,
                model=body.model,
                metadata=body.metadata,
                created_by=user.id,
            )
        )
        upd: dict[str, Any] = {"updated_at": sa.func.now()}
        if body.publish:
            upd["published_version"] = next_ver
        await conn.execute(
            prompts_table.update().where(prompts_table.c.id == prompt_id).values(**upd)
        )
    await _user_store(request).write_audit(
        user, "prompt.version.create", "prompt", str(prompt_id), {"version": next_ver}
    )
    return {
        "id": str(vid),
        "prompt_id": str(prompt_id),
        "version": next_ver,
        "variables": variables,
        "published": body.publish,
    }


@router.post("/prompts/{prompt_id}/publish")
async def publish_prompt_version(
    prompt_id: uuid.UUID,
    body: PublishPromptRequest,
    request: Request,
    user: Annotated[UserRecord, Depends(require_user)],
) -> dict[str, Any]:
    async with _engine(request).begin() as conn:
        prompt = (
            (await conn.execute(sa.select(prompts_table).where(prompts_table.c.id == prompt_id)))
            .mappings()
            .one_or_none()
        )
        if prompt is None:
            raise ApiError(404, "prompt_not_found", "Prompt not found.")
        if prompt["team_id"] is not None:
            resolve_team_scope(user, prompt["team_id"])
        exists = await conn.scalar(
            sa.select(prompt_versions.c.id).where(
                prompt_versions.c.prompt_id == prompt_id,
                prompt_versions.c.version == body.version,
            )
        )
        if exists is None:
            raise ApiError(404, "version_not_found", "Prompt version not found.")
        await conn.execute(
            prompts_table.update()
            .where(prompts_table.c.id == prompt_id)
            .values(published_version=body.version, updated_at=sa.func.now())
        )
    await _user_store(request).write_audit(
        user, "prompt.publish", "prompt", str(prompt_id), {"version": body.version}
    )
    return {"prompt_id": str(prompt_id), "published_version": body.version}


@router.get("/evaluations/datasets")
async def list_datasets(
    request: Request,
    user: Annotated[UserRecord, Depends(require_user)],
) -> list[dict[str, Any]]:
    async with _engine(request).connect() as conn:
        rows = (
            (
                await conn.execute(
                    sa.select(eval_datasets).order_by(eval_datasets.c.created_at.desc())
                )
            )
            .mappings()
            .all()
        )
    return [
        {
            "id": str(r["id"]),
            "name": r["name"],
            "description": r["description"],
            "team_id": str(r["team_id"]) if r["team_id"] else None,
            "item_count": len(r["items"]),
            "items": r["items"],
            "created_at": r["created_at"].isoformat(),
        }
        for r in rows
        if user.role == "admin" or r["team_id"] in (None, user.team_id)
    ]


@router.post("/evaluations/datasets", status_code=201)
async def create_dataset(
    body: CreateDatasetRequest,
    request: Request,
    user: Annotated[UserRecord, Depends(require_user)],
) -> dict[str, Any]:
    team_id = resolve_team_scope(user, body.team_id) if user.role != "admin" else body.team_id
    did = uuid.uuid4()
    items = [item.model_dump() for item in body.items]
    async with _engine(request).begin() as conn:
        await conn.execute(
            eval_datasets.insert().values(
                id=did,
                name=body.name,
                description=body.description,
                team_id=team_id,
                items=items,
            )
        )
    await _user_store(request).write_audit(
        user, "eval.dataset.create", "eval_dataset", str(did), {"items": len(items)}
    )
    return {"id": str(did), "name": body.name, "item_count": len(items)}


@router.get("/evaluations/runs")
async def list_eval_runs(
    request: Request,
    _: Annotated[UserRecord, Depends(require_user)],
) -> list[dict[str, Any]]:
    async with _engine(request).connect() as conn:
        rows = (
            (await conn.execute(sa.select(eval_runs).order_by(eval_runs.c.created_at.desc())))
            .mappings()
            .all()
        )
    return [
        {
            "id": str(r["id"]),
            "dataset_id": str(r["dataset_id"]),
            "name": r["name"],
            "status": r["status"],
            "prompt_id": str(r["prompt_id"]) if r["prompt_id"] else None,
            "prompt_version": r["prompt_version"],
            "models": r["models"],
            "summary": r["summary"],
            "created_at": r["created_at"].isoformat(),
            "completed_at": r["completed_at"].isoformat() if r["completed_at"] else None,
        }
        for r in rows
    ]


@router.post("/evaluations/runs", status_code=201)
async def run_evaluation(
    body: CreateEvalRunRequest,
    request: Request,
    user: Annotated[UserRecord, Depends(require_user)],
) -> dict[str, Any]:
    engine = _engine(request)
    settings = request.app.state.settings
    registry: ProviderRegistry = request.app.state.providers
    executor: ResilientExecutor = request.app.state.executor

    async with engine.connect() as conn:
        dataset = (
            (
                await conn.execute(
                    sa.select(eval_datasets).where(eval_datasets.c.id == body.dataset_id)
                )
            )
            .mappings()
            .one_or_none()
        )
        if dataset is None:
            raise ApiError(404, "dataset_not_found", "Evaluation dataset not found.")
        prompt_rows: list[Any] = []
        if body.prompt_id is not None:
            q = sa.select(prompt_versions).where(prompt_versions.c.prompt_id == body.prompt_id)
            if body.prompt_versions:
                q = q.where(prompt_versions.c.version.in_(body.prompt_versions))
            prompt_rows = list(
                (await conn.execute(q.order_by(prompt_versions.c.version))).mappings().all()
            )
            if not prompt_rows:
                raise ApiError(404, "prompt_not_found", "Prompt version(s) not found.")

    run_id = uuid.uuid4()
    versions_to_test: list[Any] = list(prompt_rows) if prompt_rows else [None]
    async with engine.begin() as conn:
        await conn.execute(
            eval_runs.insert().values(
                id=run_id,
                dataset_id=body.dataset_id,
                name=body.name,
                status="running",
                prompt_id=body.prompt_id,
                prompt_version=body.prompt_versions[0] if len(body.prompt_versions) == 1 else None,
                models=body.models,
                created_by=user.id,
            )
        )

    results_to_save: list[dict[str, Any]] = []
    buckets: dict[str, dict[str, Any]] = {}

    for pver in versions_to_test:
        ver_num = pver["version"] if pver else None
        for model_name in body.models:
            key_label = f"{model_name}@v{ver_num}" if ver_num is not None else model_name
            bucket = buckets.setdefault(
                key_label,
                {
                    "model": model_name,
                    "prompt_version": ver_num,
                    "total": 0,
                    "passed": 0,
                    "score_sum": 0.0,
                    "latency_sum": 0.0,
                    "cost_inr": Decimal(0),
                    "tokens": 0,
                },
            )
            for idx, item in enumerate(dataset["items"]):
                vars_map = dict(item.get("variables") or {})
                if "input" not in vars_map:
                    vars_map["input"] = item["input"]
                messages: list[dict[str, Any]] = []
                if pver and pver["system_prompt"]:
                    messages.append(
                        {
                            "role": "system",
                            "content": render_template(pver["system_prompt"], vars_map),
                        }
                    )
                user_content = (
                    render_template(pver["template"], vars_map) if pver else str(item["input"])
                )
                messages.append({"role": "user", "content": user_content})

                started = time.perf_counter()
                output_text: str | None = None
                err_msg: str | None = None
                cost = Decimal(0)
                tokens = 0
                try:
                    provider, resolved_model = registry.resolve(model_name, None, None, settings)
                    completion = await executor.complete(
                        [(provider, resolved_model)],
                        {"model": resolved_model, "messages": messages, "temperature": 0.0},
                        f"eval-{run_id}-{idx}",
                    )
                    output_text = (
                        completion.choices[0].message.content if completion.choices else None
                    )
                    tok = read_usage(completion)
                    if tok is not None:
                        tokens = tok.total
                        price = price_for(settings, provider.name, resolved_model)
                        if price is not None:
                            cost = price.cost(tok.input, tok.output)
                    passed, score = score_output(output_text, item.get("expected"))
                except Exception as error:
                    passed, score = False, 0.0
                    err_msg = type(error).__name__
                latency_ms = round((time.perf_counter() - started) * 1000, 2)

                bucket["total"] += 1
                if passed:
                    bucket["passed"] += 1
                bucket["score_sum"] += score
                bucket["latency_sum"] += latency_ms
                bucket["cost_inr"] += cost
                bucket["tokens"] += tokens

                results_to_save.append(
                    {
                        "id": uuid.uuid4(),
                        "run_id": run_id,
                        "item_index": idx,
                        "model": model_name,
                        "prompt_version": ver_num,
                        "output_text": output_text,
                        "expected_text": item.get("expected"),
                        "passed": passed,
                        "score": score,
                        "latency_ms": latency_ms,
                        "cost_inr": cost,
                        "tokens": tokens,
                        "error": err_msg,
                    }
                )

    summary = {
        k: {
            "model": v["model"],
            "prompt_version": v["prompt_version"],
            "total": v["total"],
            "passed": v["passed"],
            "accuracy": round(v["passed"] / v["total"], 4) if v["total"] else 0.0,
            "avg_score": round(v["score_sum"] / v["total"], 4) if v["total"] else 0.0,
            "avg_latency_ms": round(v["latency_sum"] / v["total"], 2) if v["total"] else 0.0,
            "total_cost_inr": str(v["cost_inr"]),
            "total_tokens": v["tokens"],
        }
        for k, v in buckets.items()
    }
    async with engine.begin() as conn:
        if results_to_save:
            await conn.execute(eval_results.insert(), results_to_save)
        await conn.execute(
            eval_runs.update()
            .where(eval_runs.c.id == run_id)
            .values(status="completed", summary=summary, completed_at=datetime.now(UTC))
        )
    await _user_store(request).write_audit(
        user, "eval.run.create", "eval_run", str(run_id), {"models": body.models}
    )
    return {"id": str(run_id), "status": "completed", "summary": summary}


@router.get("/evaluations/runs/{run_id}")
async def get_eval_run(
    run_id: uuid.UUID,
    request: Request,
    _: Annotated[UserRecord, Depends(require_user)],
) -> dict[str, Any]:
    async with _engine(request).connect() as conn:
        run = (
            (await conn.execute(sa.select(eval_runs).where(eval_runs.c.id == run_id)))
            .mappings()
            .one_or_none()
        )
        if run is None:
            raise ApiError(404, "eval_run_not_found", "Evaluation run not found.")
        rows = (
            (
                await conn.execute(
                    sa.select(eval_results)
                    .where(eval_results.c.run_id == run_id)
                    .order_by(eval_results.c.item_index.asc(), eval_results.c.model.asc())
                )
            )
            .mappings()
            .all()
        )
    return {
        "id": str(run["id"]),
        "dataset_id": str(run["dataset_id"]),
        "name": run["name"],
        "status": run["status"],
        "prompt_id": str(run["prompt_id"]) if run["prompt_id"] else None,
        "prompt_version": run["prompt_version"],
        "models": run["models"],
        "summary": run["summary"],
        "created_at": run["created_at"].isoformat(),
        "completed_at": run["completed_at"].isoformat() if run["completed_at"] else None,
        "results": [
            {
                "id": str(r["id"]),
                "item_index": r["item_index"],
                "model": r["model"],
                "prompt_version": r["prompt_version"],
                "output_text": r["output_text"],
                "expected_text": r["expected_text"],
                "passed": r["passed"],
                "score": r["score"],
                "latency_ms": r["latency_ms"],
                "cost_inr": str(r["cost_inr"]) if r["cost_inr"] is not None else None,
                "tokens": r["tokens"],
                "error": r["error"],
            }
            for r in rows
        ],
    }
