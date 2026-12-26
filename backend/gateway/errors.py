"""OpenAI-style error responses that never carry internal detail."""

import structlog
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from gateway.guardrails import redact_pii


class ApiError(Exception):
    def __init__(
        self,
        status: int,
        code: str,
        message: str,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(code)
        self.status = status
        self.code = code
        self.message = message
        self.headers = headers


def error_body(status: int, code: str, message: str, param: str | None = None) -> dict[str, object]:
    kinds = {401: "authentication_error", 403: "permission_error"}
    kind = kinds.get(status, "invalid_request_error" if status < 500 else "api_error")
    request_id = structlog.contextvars.get_contextvars().get("request_id")
    return {
        "error": {
            "message": message,
            "type": kind,
            "param": param,
            "code": code,
            "request_id": request_id,
        }
    }


async def _api_error(_: Request, error: Exception) -> JSONResponse:
    assert isinstance(error, ApiError)  # noqa: S101 - registered for ApiError only
    headers: dict[str, str] = {}
    if error.status == 401:
        headers["WWW-Authenticate"] = "Bearer"
    if error.headers:
        headers.update(error.headers)
    return JSONResponse(
        error_body(error.status, error.code, error.message),
        error.status,
        headers=headers or None,
    )


async def _validation_error(_: Request, error: Exception) -> JSONResponse:
    assert isinstance(error, RequestValidationError)  # noqa: S101
    first = error.errors()[0]
    # The location and reason only: the rejected input may hold prompts.
    param = ".".join(str(part) for part in first["loc"] if part != "body") or None
    safe_msg, _types = redact_pii(str(first["msg"]))
    message = f"Invalid request: {param or 'body'}: {safe_msg}"
    return JSONResponse(error_body(422, "invalid_request", message, param), 422)


async def _unexpected_error(_: Request, error: Exception) -> JSONResponse:
    structlog.get_logger("gateway.error").error(
        "unhandled_exception", error_type=type(error).__name__
    )
    return JSONResponse(
        error_body(500, "internal_error", "An internal server error occurred."),
        500,
    )


class UnhandledJsonMiddleware:
    """Turns unexpected route exceptions into JSON 500s inside CORSMiddleware."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        started = False

        async def tracked_send(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, receive, tracked_send)
        except Exception as error:
            structlog.get_logger("gateway.error").exception(
                "unhandled_exception", error_type=type(error).__name__
            )
            if started:
                raise
            response = JSONResponse(
                error_body(500, "internal_error", "An internal server error occurred."),
                500,
            )
            await response(scope, receive, send)


def install_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(ApiError, _api_error)
    app.add_exception_handler(RequestValidationError, _validation_error)
    app.add_exception_handler(Exception, _unexpected_error)
