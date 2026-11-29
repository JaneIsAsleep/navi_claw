"""Exercise real HTTP draining and ASGI cleanup rather than only config values."""
import asyncio
from contextlib import asynccontextmanager, suppress

import httpx
import pytest
from fastapi import FastAPI

from navi.server import create_server


@pytest.mark.asyncio
async def test_stalled_http_request_is_cancelled_and_lifespan_cleanup_runs():
    started, cancelled, cleaned = asyncio.Event(), asyncio.Event(), asyncio.Event()

    @asynccontextmanager
    async def lifespan(app):
        yield
        cleaned.set()

    app = FastAPI(lifespan=lifespan)

    @app.get('/slow-read')
    async def slow_read():
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    server = create_server(app)
    server.config.port = 0
    server.config.log_level = 'critical'
    serving = asyncio.create_task(server.serve())
    request = None
    try:
        async with asyncio.timeout(10):
            while not server.started:
                await asyncio.sleep(0.01)
        port = server.servers[0].sockets[0].getsockname()[1]
        async with httpx.AsyncClient(trust_env=False, timeout=15) as client:
            request = asyncio.create_task(client.get(f'http://127.0.0.1:{port}/slow-read'))
            await asyncio.wait_for(started.wait(), timeout=5)
            server.should_exit = True
            await asyncio.wait_for(serving, timeout=8)
            assert cancelled.is_set() and cleaned.is_set()
            with suppress(httpx.HTTPError):
                await request
    finally:
        server.should_exit = True
        if request and not request.done():
            request.cancel()
            await asyncio.gather(request, return_exceptions=True)
        if not serving.done():
            serving.cancel()
            await asyncio.gather(serving, return_exceptions=True)
