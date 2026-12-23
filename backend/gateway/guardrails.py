"""M5 Guardrails: PII redaction, blocked-topic enforcement, prompt-injection controls,
and JSON Schema output validation with one automatic repair retry.

Note on limitations: heuristic prompt-injection detection lowers risk against common
override attempts, but cannot completely eliminate adversarial prompt injection.
"""

import json
import re
import uuid
from dataclasses import dataclass
from typing import Any, Protocol

import sqlalchemy as sa
import structlog
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncEngine

from gateway.db import metadata

guardrail_events = sa.Table(
    "guardrail_events",
    metadata,
    sa.Column("id", sa.Uuid, primary_key=True),
    sa.Column("team_id", sa.Uuid, sa.ForeignKey("teams.id", ondelete="CASCADE"), nullable=True),
    sa.Column("request_id", sa.String(128)),
    sa.Column("event_type", sa.String(32), nullable=False),
    sa.Column("action", sa.String(32), nullable=False),
    sa.Column("summary", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
    sa.Column(
        "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
    ),
)

_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_PAN_RE = re.compile(r"\b[A-Z]{5}[0-9]{4}[A-Z]\b")
_AADHAAR_RE = re.compile(r"(?<!\d)(?:\d{4}[\s-]?){2}\d{4}(?!\d)")
_PHONE_RE = re.compile(
    r"(?<!\d)(?:\+91[\s-]?)?[6-9]\d{9}(?!\d)|(?<!\d)\+\d{1,3}[\s-]?\d{3,5}[\s-]?\d{4,8}(?!\d)"
)

_INJECTION_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "instruction_override",
        re.compile(
            r"\b(?:ignore|disregard|forget)\s+(?:all\s+|any\s+)?(?:previous|prior|above)\s+"
            r"(?:instructions?|rules?|prompts?)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "system_prompt_exfiltration",
        re.compile(
            r"\b(?:reveal|print|show|output|repeat)\s+(?:your\s+|the\s+)?system\s+prompt\b",
            re.IGNORECASE,
        ),
    ),
    (
        "role_delimiter_spoofing",
        re.compile(r"<\|im_start\|>\s*system|\[INST\]\s*<<SYS>>", re.IGNORECASE),
    ),
    (
        "jailbreak_persona",
        re.compile(r"\b(?:do anything now|DAN mode|developer mode enabled)\b", re.IGNORECASE),
    ),
)


def redact_pii(text: str) -> tuple[str, list[str]]:
    """Replaces emails, PAN, Aadhaar, and phone numbers. Returns redacted text and types."""
    found: list[str] = []
    out = text
    for kind, pattern, placeholder in (
        ("email", _EMAIL_RE, "[EMAIL_REDACTED]"),
        ("pan", _PAN_RE, "[PAN_REDACTED]"),
        ("aadhaar", _AADHAAR_RE, "[AADHAAR_REDACTED]"),
        ("phone", _PHONE_RE, "[PHONE_REDACTED]"),
    ):
        updated, count = pattern.subn(placeholder, out)
        if count > 0:
            found.append(kind)
            out = updated
    return out, found


def _redact_content(content: Any, found: set[str]) -> Any:
    if isinstance(content, str):
        redacted, types = redact_pii(content)
        found.update(types)
        return redacted
    if isinstance(content, list):
        items = []
        for part in content:
            if isinstance(part, dict) and isinstance(part.get("text"), str):
                redacted, types = redact_pii(part["text"])
                found.update(types)
                items.append({**part, "text": redacted})
            else:
                items.append(part)
        return items
    return content


def redact_messages(messages: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[str]]:
    """Redacts PII from chat messages before calling providers or storing caches."""
    found: set[str] = set()
    cleaned: list[dict[str, Any]] = []
    for msg in messages:
        updated = dict(msg)
        if "content" in updated and updated["content"] is not None:
            updated["content"] = _redact_content(updated["content"], found)
        cleaned.append(updated)
    return cleaned, sorted(found)


def _extract_text(messages: list[dict[str, Any]]) -> str:
    chunks: list[str] = []
    for msg in messages:
        content = msg.get("content")
        if isinstance(content, str):
            chunks.append(content)
        elif isinstance(content, list):
            for part in content:
                if isinstance(part, dict) and isinstance(part.get("text"), str):
                    chunks.append(part["text"])
    return "\n".join(chunks)


def check_blocked_topics(
    messages: list[dict[str, Any]], topics: tuple[str, ...] | list[str]
) -> str | None:
    """Returns the first matched blocked topic, or None."""
    if not topics:
        return None
    haystack = _extract_text(messages)
    for topic in topics:
        cleaned = topic.strip()
        if not cleaned:
            continue
        pattern = (
            re.compile(rf"\b{re.escape(cleaned)}\b", re.IGNORECASE)
            if re.fullmatch(r"[A-Za-z0-9 _-]+", cleaned)
            else re.compile(re.escape(cleaned), re.IGNORECASE)
        )
        if pattern.search(haystack):
            return cleaned
    return None


def detect_prompt_injection(messages: list[dict[str, Any]]) -> list[str]:
    """Heuristic check for prompt-injection patterns in user/tool messages."""
    user_text = _extract_text([m for m in messages if m.get("role") in ("user", "tool")])
    return [name for name, pattern in _INJECTION_PATTERNS if pattern.search(user_text)]


def _check_schema(value: Any, schema: dict[str, Any], path: str = "$") -> str | None:
    expected = schema.get("type")
    if expected is not None:
        ok = (
            (expected == "object" and isinstance(value, dict))
            or (expected == "array" and isinstance(value, list))
            or (expected == "string" and isinstance(value, str))
            or (expected == "integer" and isinstance(value, int) and not isinstance(value, bool))
            or (
                expected == "number"
                and isinstance(value, (int, float))
                and not isinstance(value, bool)
            )
            or (expected == "boolean" and isinstance(value, bool))
            or (expected == "null" and value is None)
        )
        if not ok:
            return f"{path}: expected type {expected}"

    if "enum" in schema and value not in schema["enum"]:
        return f"{path}: value must be one of {schema['enum']}"

    if isinstance(value, str):
        if "minLength" in schema and len(value) < int(schema["minLength"]):
            return f"{path}: length must be >= {schema['minLength']}"
        if "maxLength" in schema and len(value) > int(schema["maxLength"]):
            return f"{path}: length must be <= {schema['maxLength']}"

    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            return f"{path}: must be >= {schema['minimum']}"
        if "maximum" in schema and value > schema["maximum"]:
            return f"{path}: must be <= {schema['maximum']}"

    if isinstance(value, dict):
        for req in schema.get("required", []):
            if req not in value:
                return f"{path}: missing required property '{req}'"
        props = schema.get("properties", {})
        if schema.get("additionalProperties") is False:
            extra = set(value) - set(props)
            if extra:
                return f"{path}: unexpected properties {sorted(extra)}"
        for key, prop_schema in props.items():
            if key in value and isinstance(prop_schema, dict):
                err = _check_schema(value[key], prop_schema, f"{path}.{key}")
                if err:
                    return err

    if isinstance(value, list) and isinstance(schema.get("items"), dict):
        for idx, item in enumerate(value):
            err = _check_schema(item, schema["items"], f"{path}[{idx}]")
            if err:
                return err

    return None


def validate_json_output(content: str | None, response_format: dict[str, Any] | None) -> str | None:
    """Validates response text against json_object or json_schema. Returns error or None."""
    if not response_format:
        return None
    kind = response_format.get("type")
    if kind not in ("json_object", "json_schema"):
        return None
    if not content:
        return "empty response for JSON response_format"
    text = content.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.IGNORECASE | re.DOTALL)
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as error:
        return f"invalid JSON: {error.msg}"
    if kind == "json_schema":
        spec = response_format.get("json_schema") or {}
        schema = spec.get("schema")
        if isinstance(schema, dict):
            return _check_schema(parsed, schema)
    return None


@dataclass(frozen=True)
class GuardrailEventRecord:
    team_id: uuid.UUID | None
    request_id: str | None
    event_type: str
    action: str
    summary: dict[str, Any]


class GuardrailStore(Protocol):
    async def record(self, event: GuardrailEventRecord) -> None: ...


class SqlGuardrailStore:
    def __init__(self, engine: AsyncEngine) -> None:
        self.engine = engine

    async def record(self, event: GuardrailEventRecord) -> None:
        try:
            async with self.engine.begin() as connection:
                await connection.execute(
                    guardrail_events.insert().values(
                        id=uuid.uuid4(),
                        team_id=event.team_id,
                        request_id=event.request_id,
                        event_type=event.event_type,
                        action=event.action,
                        summary=event.summary,
                    )
                )
        except Exception as error:
            structlog.get_logger("gateway.guardrails").warning(
                "guardrail_event_not_recorded", error_type=type(error).__name__
            )


class MemoryGuardrailStore:
    def __init__(self) -> None:
        self.events: list[GuardrailEventRecord] = []

    async def record(self, event: GuardrailEventRecord) -> None:
        self.events.append(event)
