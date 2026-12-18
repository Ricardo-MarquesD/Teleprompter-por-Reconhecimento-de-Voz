from __future__ import annotations

import asyncio
import json
import logging
import secrets

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Query,
    WebSocket,
    WebSocketDisconnect,
    status,
)
from fastapi.concurrency import run_in_threadpool

from common.paths import LOCAL_DIR, MODELS_DIR
from tp_process.security import TOKEN, require_token
from tp_process.service.device_config import (
    list_input_devices,
    load_device_config,
    select_device,
)
from tp_process.service.engine import engine
from tp_process.service.models import DeviceSelectRequest, parse_incoming

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api")
ws_router = APIRouter()


def _token_is_valid(token: str) -> bool:
    if not token:
        return False
    try:
        return secrets.compare_digest(token, TOKEN)
    except (TypeError, ValueError):
        return False


@router.get("/health")
async def health():
    # Aberto (sem token): só flags. Nada de texto falado nem caminhos aqui.
    return {
        "status": "ok",
        "service": "tp_process",
        "active": engine.active,
        "warm": engine.warm,
        "script_ready": (LOCAL_DIR / "slug_script.json").exists(),
        "model_ready": (MODELS_DIR / "model-pt").exists(),
    }


@router.get("/diagnostics", dependencies=[Depends(require_token)])
async def diagnostics():
    return {
        "script_path": str(LOCAL_DIR / "slug_script.json"),
        "model_path": str(MODELS_DIR / "model-pt"),
        "diagnostics": engine.diagnostics(),
    }


@router.get("/devices", dependencies=[Depends(require_token)])
async def get_devices():
    # Relê a lista do PortAudio (mic USB conectado depois do start) se ocioso.
    await run_in_threadpool(engine.refresh_devices)
    devices = await run_in_threadpool(list_input_devices)
    selected = await run_in_threadpool(load_device_config)
    return {
        "devices": [item.model_dump() for item in devices],
        "selected": selected.model_dump(),
    }


@router.post("/devices", dependencies=[Depends(require_token)])
async def post_devices(body: DeviceSelectRequest):
    try:
        selected = await run_in_threadpool(select_device, body.device_id)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error

    # Teleprompter ativo: aplica o novo microfone na hora (antes só valia no próximo start).
    if engine.active:
        try:
            await run_in_threadpool(engine.restart_capture)
        except Exception as error:
            logger.exception("Falha ao reiniciar captura com o novo dispositivo")
            raise HTTPException(
                status_code=500,
                detail=f"Dispositivo salvo, mas a captura falhou: {error}",
            ) from error
    return {"status": "ok", "selected": selected.model_dump()}


@ws_router.websocket("/ws/teleprompter")
async def teleprompter_ws(
    websocket: WebSocket,
    token: str = Query(default=""),
):
    if not _token_is_valid(token):
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
        return

    await websocket.accept()
    loop = asyncio.get_running_loop()
    client = websocket.client
    logger.info("WebSocket conectado: %s", client)

    async def emit(message) -> None:
        payload = message.model_dump()
        await websocket.send_json(payload)
        # Hot path: DEBUG evita I/O de log a cada partial/position.
        logger.debug("WS → %s", payload)

    engine.bind(loop, emit)

    try:
        while True:
            frame = await websocket.receive()
            if frame["type"] == "websocket.disconnect":
                raise WebSocketDisconnect(frame.get("code", 1000))
            text = frame.get("text")
            logger.info("WS ← %s", (text or "<binário>")[:500])
            try:
                if text is None:
                    raise ValueError("frames binários não são suportados")
                raw = json.loads(text)
                if not isinstance(raw, dict):
                    raise ValueError("esperado um objeto JSON")
                message = parse_incoming(raw)
            except Exception as error:
                logger.warning("Mensagem WS inválida: %s (%s)", (text or "<binário>")[:500], error)
                await websocket.send_json(
                    {"type": "error", "detail": f"Mensagem inválida: {error}"}
                )
                continue

            try:
                outgoing = await run_in_threadpool(engine.handle_message, message)
            except FileNotFoundError as error:
                logger.warning("Recurso ausente: %s", error)
                await websocket.send_json({"type": "error", "detail": str(error)})
                continue
            except Exception as error:
                logger.exception("Erro ao processar mensagem WS")
                await websocket.send_json({"type": "error", "detail": str(error)})
                continue

            for item in outgoing:
                await emit(item)
    except WebSocketDisconnect:
        logger.info("WebSocket desconectado: %s", client)
    finally:
        # Fora do event loop: stop() faz join de thread/stream de áudio.
        await run_in_threadpool(engine.unbind, emit)
