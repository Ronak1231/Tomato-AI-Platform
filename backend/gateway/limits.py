"""Caps the size of a request body before anything parses it."""

from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from gateway.errors import error_body


class BodyLimitMiddleware:
    """Rejects an oversized body with 413, declared or not.

    The body is read here, up to the limit, and replayed to the application. Raising
    from inside receive() would not work: FastAPI turns that into a 400.
    """

    def __init__(self, app: ASGIApp, max_bytes: int) -> None:
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        declared = Headers(scope=scope).get("content-length", "")
        if declared.isdecimal() and int(declared) > self.max_bytes:
            await self._reject(scope, receive, send)
            return

        body = bytearray()
        interrupted: Message | None = None
        while True:
            message = await receive()
            if message["type"] != "http.request":
                interrupted = message  # the client left while sending
                break
            body.extend(message.get("body", b""))
            if len(body) > self.max_bytes:
                await self._reject(scope, receive, send)
                return
            if not message.get("more_body", False):
                break

        queued: list[Message] = [
            {"type": "http.request", "body": bytes(body), "more_body": interrupted is not None}
        ]
        if interrupted is not None:
            queued.append(interrupted)

        async def replay() -> Message:
            # Afterwards the real channel is used, so disconnects are still seen.
            return queued.pop(0) if queued else await receive()

        await self.app(scope, replay, send)

    async def _reject(self, scope: Scope, receive: Receive, send: Send) -> None:
        response = JSONResponse(
            error_body(413, "request_too_large", "The request body is too large."), 413
        )
        await response(scope, receive, send)
