"""Cancels work that has no response yet when the HTTP caller goes away."""

import asyncio
from collections.abc import Callable, Coroutine
from typing import Any, TypeVar

from starlette.types import Receive

T = TypeVar("T")


class ClientDisconnected(Exception):
    """The caller closed the connection before there was a response to send."""


async def _wait_for_disconnect(receive: Receive) -> None:
    # receive() suspends until the server has something to report, so this does not poll.
    while (await receive())["type"] != "http.disconnect":
        pass


async def run_until_disconnect(
    receive: Receive, operation: Callable[[], Coroutine[Any, Any, T]]
) -> T:
    """Returns or raises what the operation does, unless the caller disconnects first.

    Then the operation is cancelled and ClientDisconnected is raised. Call this only after
    the request body has been read, because it consumes the messages that follow.
    """
    watcher = asyncio.create_task(_wait_for_disconnect(receive))
    work: asyncio.Task[T] | None = None
    try:
        # One step for the watcher: a caller that has already gone starts no provider call.
        await asyncio.sleep(0)
        if not watcher.done():
            work = asyncio.create_task(operation())
            await asyncio.wait({work, watcher}, return_when=asyncio.FIRST_COMPLETED)
            if work.done():
                return work.result()
        watcher.result()  # a failing receive() is an error, not a disconnect
        raise ClientDisconnected
    finally:
        # Also reached when this task itself is cancelled. Neither task outlives the call.
        tasks: list[asyncio.Task[Any]] = [watcher] if work is None else [watcher, work]
        for task in tasks:
            task.cancel()
        await asyncio.wait(tasks)
        for task in tasks:
            if not task.cancelled():
                task.exception()  # retrieved, so that asyncio does not report it as lost
