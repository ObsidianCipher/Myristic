"""Hardening (step D): no secret ships in the source, the cloud API fails closed, the dashboard
WebSocket is local-only unless a token is set, and the unused SQLAlchemy skeleton is gone."""
import asyncio
import importlib.util
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.config import Settings
from app.services.ws_hub import WebSocketHub

BACKEND = Path(__file__).resolve().parents[1]


# --- cloud API key -----------------------------------------------------------------------------

def test_no_cloud_api_key_ships_in_the_source():
    assert Settings.__dataclass_fields__["cloud_api_key"].default != "myristic-prototype-key"
    for path in list((BACKEND / "app").rglob("*.py")) + [BACKEND / "profiles" / "demo.env"]:
        assert "myristic-prototype-key" not in path.read_text(encoding="utf-8"), path


def test_an_unset_key_matches_nothing():
    from app.api.cloud import api_key_matches
    assert not api_key_matches("", "")
    assert not api_key_matches(None, "")
    assert not api_key_matches("anything", "")
    assert api_key_matches("k" * 20, "k" * 20)
    assert not api_key_matches("k" * 19, "k" * 20)


def test_cloud_api_is_closed_when_no_key_is_configured(monkeypatch):
    import app.api.cloud as cloud_api
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    monkeypatch.setattr(cloud_api, "settings", replace(cloud_api.settings, cloud_api_key=""))
    app = FastAPI()
    app.include_router(cloud_api.router)
    client = TestClient(app)
    for headers in ({}, {"X-Api-Key": ""}, {"X-Api-Key": "guess"}):
        assert client.get("/cloud/stats", headers=headers).status_code == 503
        assert client.post("/cloud/ingest", json=[], headers=headers).status_code == 503


def test_http_cloud_client_refuses_to_start_without_a_key(monkeypatch):
    import app.deps as deps

    monkeypatch.setattr(deps, "settings", replace(deps.settings, cloud_client="http:http://cloud.example",
                                                  cloud_api_key=""))
    with pytest.raises(ValueError, match="CLOUD_API_KEY"):
        deps.get_cloud_client.__wrapped__()


# --- WebSocket ---------------------------------------------------------------------------------

class FakeSocket:
    def __init__(self, host, token=None):
        self.client = None if host is None else SimpleNamespace(host=host, port=5000)
        self.query_params = {} if token is None else {"token": token}
        self.closed = None
        self.accepted = False

    async def close(self, code=1000, reason=""):
        self.closed = (code, reason)

    async def accept(self):
        self.accepted = True


def hub(token=""):
    return WebSocketHub(SimpleNamespace(), SimpleNamespace(), SimpleNamespace(), token=token)


def serve(h, socket):
    asyncio.run(h.serve(socket))
    return socket


def test_remote_client_is_rejected_when_no_token_is_set():
    socket = serve(hub(), FakeSocket("203.0.113.9"))
    assert socket.closed == (1008, "token required for remote clients")
    assert not socket.accepted


def test_remote_client_without_a_valid_token_is_rejected_when_a_token_is_set():
    for offered in (None, "wrong"):
        socket = serve(hub("secret"), FakeSocket("203.0.113.9", offered))
        assert socket.closed == (1008, "invalid token")
        assert not socket.accepted


def test_loopback_clients_are_local():
    for host in ("127.0.0.1", "::1", "localhost", "testclient", None):
        assert WebSocketHub._is_local(FakeSocket(host)), host
    for host in ("203.0.113.9", "10.0.0.5", "192.168.1.20", "0.0.0.0"):
        assert not WebSocketHub._is_local(FakeSocket(host)), host


def test_status_reports_the_auth_mode():
    assert hub().status()["auth"] == "local_only"
    assert hub("secret").status()["auth"] == "token"


# --- the SQLAlchemy skeleton is gone -----------------------------------------------------------

def test_sqlalchemy_skeleton_is_removed():
    assert importlib.util.find_spec("app.db.models") is None
    assert importlib.util.find_spec("app.db.session") is None
    assert "sqlalchemy" not in (BACKEND / "requirements.txt").read_text(encoding="utf-8").lower()
    for path in (BACKEND / "app").rglob("*.py"):
        assert "sqlalchemy" not in path.read_text(encoding="utf-8").lower(), path
