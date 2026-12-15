"""BrokerClient contra httpx.MockTransport: cada método hace la request correcta."""

import json

import httpx
import pytest
from broker_client import BrokerClient, BrokerError

ID = "11111111-1111-4111-8111-111111111111"


def _cliente(handler):
    peticiones = []

    def envoltorio(request: httpx.Request):
        peticiones.append(request)
        return handler(request)

    http = httpx.AsyncClient(
        transport=httpx.MockTransport(envoltorio), base_url="http://broker"
    )
    return BrokerClient("http://broker", 5, http), peticiones


def _json(request):
    return json.loads(request.content)


async def test_listar_canales():
    datos = [{"id": "1", "name": "proy", "agentes": ["ana"]}]
    c, reqs = _cliente(lambda r: httpx.Response(200, json=datos))
    assert await c.listar_canales() == datos
    assert (reqs[0].method, reqs[0].url.path) == ("GET", "/v1/broker/channels")


async def test_crear_canal():
    c, reqs = _cliente(lambda r: httpx.Response(200, json={"id": "1", "name": "proy"}))
    assert (await c.crear_canal("proy"))["name"] == "proy"
    assert (reqs[0].method, reqs[0].url.path) == ("POST", "/v1/broker/channels")
    assert _json(reqs[0]) == {"name": "proy"}


async def test_unirse_devuelve_el_nombre_asignado():
    c, reqs = _cliente(lambda r: httpx.Response(200, json={"nombre_asignado": "ana-2"}))
    assert await c.unirse("proy", "ana") == "ana-2"
    assert reqs[0].url.path == "/v1/broker/join"
    assert _json(reqs[0]) == {"canal": "proy", "nombre": "ana"}


async def test_salir_acepta_204():
    c, reqs = _cliente(lambda r: httpx.Response(204))
    assert await c.salir("proy", "ana") is None
    assert reqs[0].url.path == "/v1/broker/leave"
    assert _json(reqs[0]) == {"canal": "proy", "nombre": "ana"}


async def test_enviar_devuelve_el_id():
    c, reqs = _cliente(lambda r: httpx.Response(200, json={"id": ID}))
    assert await c.enviar("proy", "ana", "bob", "hola") == ID
    assert reqs[0].url.path == "/v1/broker/messages"
    assert _json(reqs[0]) == {
        "canal": "proy",
        "de": "ana",
        "para": "bob",
        "body": "hola",
    }


async def test_acusar():
    resp = {
        "acuse_id": "a1",
        "emisor_original": "ana",
        "canal": "proy",
        "era_mensaje": True,
    }
    c, reqs = _cliente(lambda r: httpx.Response(200, json=resp))
    assert await c.acusar(ID, "bob") == resp
    assert reqs[0].url.path == f"/v1/broker/messages/{ID}/ack"
    assert _json(reqs[0]) == {"nombre": "bob"}


async def test_responder():
    c, reqs = _cliente(lambda r: httpx.Response(200, json={"id": "r1"}))
    assert await c.responder("proy", "bob", "ana", ID, "listo") == "r1"
    assert reqs[0].url.path == f"/v1/broker/messages/{ID}/reply"
    assert _json(reqs[0]) == {
        "canal": "proy",
        "de": "bob",
        "para": "ana",
        "body": "listo",
    }


async def test_id_hostil_no_altera_la_ruta():
    c, reqs = _cliente(lambda r: httpx.Response(200, json={}))
    await c.acusar("../../settings?x=1#", "bob")
    assert reqs[0].url.path.startswith("/v1/broker/messages/")
    assert reqs[0].url.path.endswith("/ack")
    assert "settings" not in reqs[0].url.path.split("/")
    assert reqs[0].url.query == b""


@pytest.mark.parametrize("status", [403, 404, 409, 422, 503])
async def test_errores_http_propagan_el_detail(status):
    c, _ = _cliente(lambda r: httpx.Response(status, json={"detail": "motivo claro"}))
    with pytest.raises(BrokerError, match="motivo claro") as exc:
        await c.enviar("proy", "ana", "bob", "x")
    assert exc.value.status == status and str(status) in str(exc.value)


async def test_error_de_validacion_en_lista():
    detalle = [{"msg": "Field required", "loc": ["body", "canal"]}]
    c, _ = _cliente(lambda r: httpx.Response(422, json={"detail": detalle}))
    with pytest.raises(BrokerError, match="Field required"):
        await c.unirse("", "x")


async def test_error_sin_cuerpo_json():
    c, _ = _cliente(lambda r: httpx.Response(502, text="<html>bad gateway</html>"))
    with pytest.raises(BrokerError, match="502"):
        await c.listar_canales()


async def test_fallo_de_conexion_es_un_error_claro():
    def cae(request):
        raise httpx.ConnectError("rechazada")

    c, _ = _cliente(cae)
    with pytest.raises(BrokerError, match="No se pudo contactar"):
        await c.listar_canales()


async def test_aclose_solo_cierra_el_cliente_propio():
    http = httpx.AsyncClient(
        transport=httpx.MockTransport(lambda r: httpx.Response(200))
    )
    await BrokerClient("http://b", 5, http).aclose()
    assert not http.is_closed  # inyectado: lo gestiona quien lo creó
    propio = BrokerClient("http://b", 5)
    await propio.aclose()
    assert propio._client.is_closed
