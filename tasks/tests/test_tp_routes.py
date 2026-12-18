import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from tp_process.router import router, ws_router
from tp_process.security import TOKEN


@pytest.fixture()
def client():
    # App sem o lifespan do main.py (não abre áudio nem carrega o Vosk).
    app = FastAPI()
    app.include_router(router)
    app.include_router(ws_router)
    with TestClient(app) as test_client:
        yield test_client


def test_health_is_open_but_exposes_no_speech_or_paths(client):
    body = client.get("/api/health").json()
    assert body["status"] == "ok"
    assert "diagnostics" not in body
    assert "script_path" not in body and "model_path" not in body


def test_diagnostics_requires_token(client):
    assert client.get("/api/diagnostics").status_code == 401
    ok = client.get("/api/diagnostics", headers={"Authorization": f"Bearer {TOKEN}"})
    assert ok.status_code == 200
    assert "last_spoken" in ok.json()["diagnostics"]


def test_websocket_rejects_bad_token(client):
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/ws/teleprompter?token=errado") as ws:
            ws.receive_json()


def test_websocket_survives_malformed_frames(client):
    with client.websocket_connect(f"/ws/teleprompter?token={TOKEN}") as ws:
        ws.send_text("isto não é json")
        assert ws.receive_json()["type"] == "error"
        ws.send_bytes(b"\x00\x01")
        assert ws.receive_json()["type"] == "error"
        ws.send_text("[1, 2]")
        assert ws.receive_json()["type"] == "error"
        ws.send_json({"type": "desconhecido"})
        assert ws.receive_json()["type"] == "error"
        # A conexão continua utilizável: parar a captura não gera resposta;
        # um salto para linha inexistente responde erro (com ou sem roteiro salvo).
        ws.send_json({"type": "operational", "state": False})
        ws.send_json({"type": "position", "line_id": "linha-que-nao-existe"})
        assert ws.receive_json()["type"] == "error"
