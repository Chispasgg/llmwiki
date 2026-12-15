"""Cliente HTTP async del broker. Cada método corresponde a un endpoint /v1/broker/*.

La frontera es inyectable: se puede pasar un `httpx.AsyncClient` (p. ej. con
`httpx.MockTransport`) para probar sin red.
"""

from urllib.parse import quote

import httpx

PREFIJO = "/v1/broker"


class BrokerError(Exception):
    """Error del broker o de la conexión; el mensaje es apto para mostrarse al agente."""

    def __init__(self, mensaje: str, status: int | None = None):
        super().__init__(mensaje)
        self.status = status


def _detalle(resp: httpx.Response) -> str:
    """Extrae `detail` del cuerpo de error (str o lista de errores de validación)."""
    try:
        detail = resp.json().get("detail")
    except (ValueError, AttributeError):
        detail = None
    if isinstance(detail, list):  # errores de validación de FastAPI
        detail = "; ".join(
            str(e.get("msg", e)) if isinstance(e, dict) else str(e) for e in detail
        )
    return str(detail) if detail else (resp.reason_phrase or "error")


class BrokerClient:
    def __init__(
        self,
        base_url: str,
        timeout: float,
        client: httpx.AsyncClient | None = None,
    ):
        self._propio = client is None
        self._client = client or httpx.AsyncClient(
            base_url=base_url.rstrip("/"), timeout=timeout
        )

    async def aclose(self) -> None:
        if self._propio:
            await self._client.aclose()

    async def _request(self, method: str, ruta: str, **kwargs):
        try:
            resp = await self._client.request(method, PREFIJO + ruta, **kwargs)
        except httpx.TransportError as e:
            raise BrokerError(
                f"No se pudo contactar con el broker: {e.__class__.__name__}"
            ) from e
        if resp.status_code >= 400:
            raise BrokerError(
                f"Broker {resp.status_code}: {_detalle(resp)}", resp.status_code
            )
        if resp.status_code == 204 or not resp.content:
            return None
        return resp.json()

    async def listar_canales(self) -> list[dict]:
        return await self._request("GET", "/channels")

    async def crear_canal(self, name: str) -> dict:
        return await self._request("POST", "/channels", json={"name": name})

    async def unirse(self, canal: str, nombre: str) -> str:
        r = await self._request(
            "POST", "/join", json={"canal": canal, "nombre": nombre}
        )
        return r["nombre_asignado"]

    async def salir(self, canal: str, nombre: str) -> None:
        await self._request("POST", "/leave", json={"canal": canal, "nombre": nombre})

    async def enviar(self, canal: str, de: str, para: str, body: str) -> str:
        r = await self._request(
            "POST",
            "/messages",
            json={"canal": canal, "de": de, "para": para, "body": body},
        )
        return r["id"]

    async def acusar(self, message_id: str, nombre: str) -> dict:
        # El id lo aporta el agente: se codifica para que no pueda alterar la ruta.
        return await self._request(
            "POST",
            f"/messages/{quote(message_id, safe='')}/ack",
            json={"nombre": nombre},
        )

    async def responder(
        self, canal: str, de: str, para: str, in_reply_to: str, body: str
    ) -> str:
        r = await self._request(
            "POST",
            f"/messages/{quote(in_reply_to, safe='')}/reply",
            json={"canal": canal, "de": de, "para": para, "body": body},
        )
        return r["id"]
