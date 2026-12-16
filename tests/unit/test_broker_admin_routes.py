"""Tests de admin_router (settings del broker) sin BD real: pool y auth simulados.

Usa el `require_superadmin` real de deps.py con un auth provider y un pool falsos.
"""

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from routes import broker as broker_routes
from services.broker.settings import BrokerSettings

B = "/v1/broker/settings"
ACTUAL = BrokerSettings(21600, 86400, 900, 20, 65536)


class _Auth:
    async def get_current_user(self, request):
        user = request.headers.get("x-user")
        if not user:
            raise HTTPException(401, "Not authenticated")
        return user


class _Pool:
    roles = {"sa": "superadmin", "adm": "admin", "usr": "viewer"}

    async def fetchrow(self, sql, *args):
        role = self.roles.get(args[0])
        return {"role": role} if role else None


def _client(peer=("8.8.8.8", 1), headers=None):
    # Peer público a propósito: estos endpoints no van tras el guard LAN.
    app = FastAPI()
    app.include_router(broker_routes.admin_router)
    app.state.pool = _Pool()
    app.state.auth_provider = _Auth()
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=peer),
        base_url="http://t",
        headers=headers,
    )


@pytest.fixture
def servicio(monkeypatch):
    estado = {"actual": ACTUAL, "update_args": None}

    async def fake_get(pool):
        return estado["actual"]

    async def fake_update(pool, **campos):
        estado["update_args"] = campos
        for k, v in campos.items():
            if not 1 <= v <= 1000:
                raise ValueError(f"{k} fuera de rango")
        estado["actual"] = BrokerSettings(**{**estado["actual"].__dict__, **campos})
        return estado["actual"]

    monkeypatch.setattr(broker_routes, "get_settings", fake_get)
    monkeypatch.setattr(broker_routes, "update_settings", fake_update)
    return estado


async def test_acceso_sin_sesion_401(servicio):
    async with _client() as c:
        assert (await c.get(B)).status_code == 401
        assert (await c.put(B, json={})).status_code == 401


@pytest.mark.parametrize("user", ["usr", "adm", "desconocido"])
async def test_no_superadmin_403(servicio, user):
    async with _client(headers={"x-user": user}) as c:
        assert (await c.get(B)).status_code == 403
        r = await c.put(B, json={"heartbeat_seconds": 5})
        assert r.status_code == 403
    assert servicio["update_args"] is None  # no llegó a persistir


async def test_superadmin_lee_los_cinco_valores_sin_guard_lan(servicio):
    async with _client(headers={"x-user": "sa"}) as c:
        r = await c.get(B)
    assert r.status_code == 200
    assert r.json() == {
        "msg_expiry_seconds": 21600,
        "channel_cleanup_seconds": 86400,
        "presence_timeout_seconds": 900,
        "heartbeat_seconds": 20,
        "max_body_bytes": 65536,
    }


async def test_put_parcial_solo_envia_campos_presentes(servicio):
    async with _client(headers={"x-user": "sa"}) as c:
        r = await c.put(B, json={"heartbeat_seconds": 5})
    assert r.status_code == 200 and r.json()["heartbeat_seconds"] == 5
    assert r.json()["msg_expiry_seconds"] == 21600
    assert servicio["update_args"] == {"heartbeat_seconds": 5}


async def test_put_sin_campos_devuelve_estado_actual(servicio):
    async with _client(headers={"x-user": "sa"}) as c:
        r = await c.put(B, json={})
    assert r.status_code == 200 and r.json()["heartbeat_seconds"] == 20
    assert servicio["update_args"] == {}


async def test_put_fuera_de_rango_422(servicio):
    async with _client(headers={"x-user": "sa"}) as c:
        r = await c.put(B, json={"heartbeat_seconds": 5000})
    assert r.status_code == 422 and "fuera de rango" in r.json()["detail"]


@pytest.mark.parametrize(
    "body",
    [
        {"heartbeat_seconds": "5"},
        {"heartbeat_seconds": 5.5},
        {"heartbeat_seconds": True},
        {"heartbeat_seconds": None},
        {"otro": 1},
    ],
)
async def test_put_modelo_estricto_422(servicio, body):
    async with _client(headers={"x-user": "sa"}) as c:
        assert (await c.put(B, json=body)).status_code == 422
    assert servicio["update_args"] is None


def test_admin_router_no_lleva_el_guard_lan():
    deps = {
        d.call
        for r in broker_routes.admin_router.routes
        for d in r.dependant.dependencies
    }
    assert broker_routes.solo_lan not in deps
