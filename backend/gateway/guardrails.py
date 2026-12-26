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
_AADHAAR_RE = re.compile(r"(?<![0-9०-९])(?:[0-9०-९]{4}[\s-]?){2}[0-9०-९]{4}(?![0-9०-९])")
_PHONE_RE = re.compile(
    r"(?<![0-9०-९])(?:\+[0-9०-९]{2}[\s-]?)?[6-9६-९][0-9०-९]{9}(?![0-9०-९])"
    r"|(?<![0-9०-९])\+[0-9०-९]{1,3}[\s-]?[0-9०-९]{3,5}[\s-]?[0-9०-९]{4,8}(?![0-9०-९])"
)
_SECRET_RE = re.compile(
    r"\b(?:tap_[0-9a-f]{12}_[A-Za-z0-9_-]{20,}|sk-[A-Za-z0-9_-]{20,}|gsk_[A-Za-z0-9]{20,}|AIza[0-9A-Za-z_-]{25,})\b"
)
# Hindi & Hinglish PII patterns (names and addresses in Devanagari or romanized Hindi).
_HINDI_NAME_RE = re.compile(
    r"(?:मेरा\s+नाम|नाम\s*[:\-]|मैं)\s+([\u0900-\u097F]{2,20}(?:\s+[\u0900-\u097F]{2,20}){0,2})"
    r"(?=\s+(?:है|हैं|बोल\s+रहा|बोल\s+रही|हूँ|हूं)|\s*[।,.!?]|$)"
)
_HINGLISH_NAME_RE = re.compile(
    r"\b(?:mera\s+naam|my\s+name\s+is)\s+([A-Za-z]{2,20}(?:\s+[A-Za-z]{2,20}){0,2})"
    r"(?=\s+(?:hai|h|he|and|from|speaking)\b|[,.!?]|$)",
    re.IGNORECASE,
)
_HINDI_ADDRESS_RE = re.compile(
    r"(?:(?:मेरा\s+)?पता\s*[:\-]?\s*[^\n।!?]{4,100}"
    r"|(?:मकान|घर|फ्लैट)\s*(?:नंबर|नं\.?|सं\.?)\s*[^\n।!?]{2,80}"
    r"|पिन\s*(?:कोड)?\s*[:\-]?\s*[0-9०-९]{6})"
)
_HINGLISH_ADDRESS_RE = re.compile(
    r"\b(?:mera\s+pata|pata\s*[:\-]|pin\s*code\s*[:\-]?)\s*(?:hai\s+)?[A-Za-z0-9०-९,./\-\s]{4,90}",
    re.IGNORECASE,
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
    """Replaces emails, PAN, Aadhaar, phones, secrets, and Hindi/Hinglish names & addresses."""
    found: list[str] = []
    out = text
    for kind, pattern, placeholder in (
        ("secret", _SECRET_RE, "[SECRET_REDACTED]"),
        ("email", _EMAIL_RE, "[EMAIL_REDACTED]"),
        ("pan", _PAN_RE, "[PAN_REDACTED]"),
        ("aadhaar", _AADHAAR_RE, "[AADHAAR_REDACTED]"),
        ("phone", _PHONE_RE, "[PHONE_REDACTED]"),
    ):
        updated, count = pattern.subn(placeholder, out)
        if count > 0:
            found.append(kind)
            out = updated

    for name_re in (_HINDI_NAME_RE, _HINGLISH_NAME_RE):
        if name_re.search(out):
            if "name" not in found:
                found.append("name")
            out = name_re.sub(
                lambda m: m.group(0).replace(m.group(1), "[NAME_REDACTED]"),
                out,
            )

    for addr_re in (_HINDI_ADDRESS_RE, _HINGLISH_ADDRESS_RE):
        updated, count = addr_re.subn("[ADDRESS_REDACTED]", out)
        if count > 0:
            if "address" not in found:
                found.append("address")
            out = updated

    return out, found


def _redact_any(value: Any, found: set[str]) -> Any:
    if isinstance(value, str):
        redacted, types = redact_pii(value)
        found.update(types)
        return redacted
    if isinstance(value, list):
        return [_redact_any(item, found) for item in value]
    if isinstance(value, tuple):
        return [_redact_any(item, found) for item in value]
    if isinstance(value, dict):
        return {k: _redact_any(v, found) for k, v in value.items()}
    return value


def redact_value(value: Any) -> tuple[Any, list[str]]:
    """Recursively redacts PII from strings, lists, and nested JSON objects."""
    found: set[str] = set()
    return _redact_any(value, found), sorted(found)


def _redact_json_or_text(raw: Any, found: set[str]) -> Any:
    if not isinstance(raw, str):
        return _redact_any(raw, found)
    stripped = raw.strip()
    if stripped.startswith(("{", "[")):
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            pass
        else:
            if isinstance(parsed, (dict, list)):
                redacted = _redact_any(parsed, found)
                return json.dumps(redacted, separators=(",", ":"))
    redacted_str, types = redact_pii(raw)
    found.update(types)
    return redacted_str


def redact_messages(messages: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[str]]:
    """Redacts PII from chat messages, nested tool calls, refusal, and names."""
    found: set[str] = set()
    cleaned: list[dict[str, Any]] = []
    for msg in messages:
        updated = dict(msg)
        if "content" in updated and updated["content"] is not None:
            updated["content"] = _redact_any(updated["content"], found)
        if isinstance(updated.get("name"), str):
            redacted_name, types = redact_pii(updated["name"])
            found.update(types)
            updated["name"] = redacted_name
        if isinstance(updated.get("refusal"), str):
            redacted_ref, types = redact_pii(updated["refusal"])
            found.update(types)
            updated["refusal"] = redacted_ref
        if isinstance(updated.get("tool_calls"), list):
            new_calls: list[Any] = []
            for call in updated["tool_calls"]:
                if isinstance(call, dict):
                    call_copy = dict(call)
                    fn = call_copy.get("function")
                    if isinstance(fn, dict):
                        fn_copy = dict(fn)
                        if "arguments" in fn_copy:
                            fn_copy["arguments"] = _redact_json_or_text(fn_copy["arguments"], found)
                        call_copy["function"] = fn_copy
                    new_calls.append(call_copy)
                else:
                    new_calls.append(_redact_any(call, found))
            updated["tool_calls"] = new_calls
        if isinstance(updated.get("function_call"), dict):
            fc = dict(updated["function_call"])
            if "arguments" in fc:
                fc["arguments"] = _redact_json_or_text(fc["arguments"], found)
            updated["function_call"] = fc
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
