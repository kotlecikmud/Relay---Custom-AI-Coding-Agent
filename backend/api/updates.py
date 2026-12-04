"""HTTP API of the update system. All real work lives in backend.updater (stdlib only)."""
from __future__ import annotations

import asyncio
from typing import Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from backend.updater import service, whatsnew
from backend.updater import runtime as updater_runtime
from backend.updater.config import load_config
from backend.updater.errors import UpdateError
from backend.updater.state import UpdateState
from backend.updater.version import read_version

router = APIRouter(prefix="/api")


class InstallRequest(BaseModel):
    expected_sha: Optional[str] = None
    force: bool = False   # install even though agent tasks are running


class PrefsRequest(BaseModel):
    auto_check: Optional[bool] = None


def _http(exc: UpdateError) -> HTTPException:
    status = {"offline": 503, "rate_limited": 429, "local_changes": 409, "release_changed": 409, "tasks_running": 409}.get(exc.code, 400)
    return HTTPException(status_code=status, detail=exc.to_dict())


@router.get("/health")
async def health():
    return {"status": "ok", "version": read_version()}


@router.get("/updates/status")
async def updates_status():
    return await asyncio.to_thread(lambda: service.status(load_config()))


@router.post("/updates/check")
async def updates_check(force: bool = True):
    return await asyncio.to_thread(lambda: service.check(load_config(), force=force))


@router.post("/updates/install")
async def updates_install(body: InstallRequest):
    cfg = load_config()
    if not body.force:
        from backend.agent.manager import agent_manager
        if agent_manager._active_tasks:
            raise HTTPException(status_code=409, detail={"code": "tasks_running", "message": "Agent tasks are running", "count": len(agent_manager._active_tasks)})
    try:
        pending = await asyncio.to_thread(lambda: service.request_update(cfg, body.expected_sha))
    except UpdateError as exc:
        raise _http(exc)

    restarting = False
    if service.is_supervised():
        # Answer first, then stop: the supervisor sees exit code 75 + pending.json and applies the update.
        asyncio.get_running_loop().call_later(1.5, lambda: updater_runtime.request_exit(service.EXIT_CODE_UPDATE))
        restarting = True
    return {"pending": pending, "restarting": restarting, "manual_restart_required": not restarting}


@router.post("/updates/cancel")
async def updates_cancel():
    service.cancel_pending(load_config())
    return {"ok": True}


@router.put("/updates/prefs")
async def updates_prefs(body: PrefsRequest):
    cfg = load_config()
    st = UpdateState(cfg)
    prefs = st.read_prefs()
    if body.auto_check is not None:
        prefs["auto_check"] = body.auto_check
    st.write_prefs(prefs)
    return service.status(load_config())


@router.get("/updates/whats-new")
async def updates_whats_new():
    return await asyncio.to_thread(lambda: whatsnew.whats_new(load_config()))


@router.post("/updates/whats-new/ack")
async def updates_whats_new_ack():
    await asyncio.to_thread(lambda: whatsnew.acknowledge(load_config()))
    return {"ok": True}


@router.post("/updates/dismiss-result")
async def updates_dismiss_result():
    UpdateState(load_config()).clear_result()
    return {"ok": True}


async def auto_check_loop() -> None:
    """Background task started with the server: look for a new release shortly after start and then periodically."""
    await asyncio.sleep(15)
    while True:
        cfg = load_config()
        interval = max(0.25, cfg.check_interval_hours) * 3600
        if cfg.auto_check and service.channel_state(cfg)["enabled"]:
            try:
                await asyncio.to_thread(lambda: service.check(cfg, force=True))
            except Exception:  # noqa: BLE001 - never let the checker kill the server
                pass
        await asyncio.sleep(interval)
