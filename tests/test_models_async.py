"""Finding #6: inventory work must not block the event loop.

``GET /api/models`` is a synchronous route, so Starlette runs it in its
threadpool. This proves an unrelated lightweight request completes while the
inventory (subprocess/filesystem work) is still running, using the real ASGI
app -- no server process, no GPU, no downloads.
"""

import asyncio
import threading

import httpx
import pytest

import app as app_module


@pytest.mark.skipif(app_module.MODEL_CATALOGUE is None, reason="catalogue unavailable")
def test_lightweight_request_completes_while_inventory_blocks(monkeypatch):
    started = threading.Event()
    release = threading.Event()

    def blocking_inspect(catalogue, py_exe, env, worker_error=None):
        started.set()
        # Hold the "inventory" until the test releases it.
        assert release.wait(timeout=5.0), "release never signalled"
        return {
            "status": "unavailable",
            "cache_path": None,
            "cache_path_origin": None,
            "worker_python": None,
            "inventory_error": {"code": "BLOCKED", "message": "held for test"},
            "models": {},
        }

    monkeypatch.setattr(app_module.model_inventory, "inspect_catalogue", blocking_inspect)

    async def scenario():
        transport = httpx.ASGITransport(app=app_module.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            models = asyncio.create_task(client.get("/api/models"))
            # Wait until the blocking inventory is actually running (in a thread).
            loop = asyncio.get_running_loop()
            assert await loop.run_in_executor(None, started.wait, 5.0)
            # While inventory is blocked, an unrelated lightweight request must
            # complete promptly -- this would hang if the event loop were blocked.
            index = await asyncio.wait_for(client.get("/"), timeout=3.0)
            assert index.status_code == 200
            release.set()
            response = await asyncio.wait_for(models, timeout=5.0)
            assert response.status_code == 200
            body = response.json()
            assert body["inventory"]["status"] == "unavailable"

    try:
        asyncio.run(scenario())
    finally:
        release.set()
