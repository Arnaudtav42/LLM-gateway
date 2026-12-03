"""Bridge one authorized provider stream to a bounded downstream SSE response."""

import asyncio
import json
from contextlib import suppress

from zerocost_gateway.domain.errors import GatewayError, ProviderUnavailableError


class StreamSink:
    def __init__(self):
        self.queue = asyncio.Queue(maxsize=16)
        self.ready = asyncio.Event()
        self.error = None
        self.task = None
        self.closed = False

    async def started(self):
        self.ready.set()

    async def emit(self, event):
        await self.queue.put(event)

    async def run(self, service, request, owner_attested_local):
        try:
            await service.complete(
                request, owner_attested_local=owner_attested_local, stream_sink=self
            )
        except asyncio.CancelledError:
            raise
        except GatewayError as exc:
            self.error = exc
            if self.ready.is_set() and not self.closed:
                await self.queue.put(
                    {
                        "error": {
                            "message": exc.message,
                            "type": exc.error_type,
                            "code": exc.code,
                            "param": None,
                        }
                    }
                )
                await self.queue.put(None)
        except Exception:
            self.error = ProviderUnavailableError()
            if self.ready.is_set() and not self.closed:
                await self.queue.put(
                    {
                        "error": {
                            "message": self.error.message,
                            "type": self.error.error_type,
                            "code": self.error.code,
                            "param": None,
                        }
                    }
                )
                await self.queue.put(None)
        else:
            await self.queue.put("[DONE]")
            await self.queue.put(None)
        finally:
            self.ready.set()

    async def start(self, service, request, owner_attested_local):
        self.task = asyncio.create_task(self.run(service, request, owner_attested_local))
        try:
            await self.ready.wait()
        except asyncio.CancelledError:
            self.closed = True
            self.task.cancel()
            with suppress(asyncio.CancelledError):
                await asyncio.shield(self.task)
            raise
        if self.error is not None:
            # This failure happened before the HTTP response was started.
            self.task.cancel()
            with suppress(asyncio.CancelledError):
                await self.task
            raise self.error
        return self

    async def events(self):
        try:
            while True:
                event = await self.queue.get()
                if event is None:
                    return
                payload = (
                    event if isinstance(event, str) else json.dumps(event, separators=(",", ":"))
                )
                yield f"data: {payload}\n\n".encode()
        finally:
            self.closed = True
            if self.task and not self.task.done():
                self.task.cancel()
                with suppress(asyncio.CancelledError):
                    await asyncio.shield(self.task)
