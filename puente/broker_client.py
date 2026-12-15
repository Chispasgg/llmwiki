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


def _exigir(datos, tipo: type, campos: tuple[str, ...] = ()):
    """Valida la forma de una respuesta 2xx antes de usarla."""
    if not isinstance(datos, tipo) or (campos and not all(c in datos for c in campos)):
        raise BrokerError("Respuesta inválida del broker: formato inesperado")
    return datos


def _texto(valor) -> str:
    if not isinstance(valor, str) or not valor:
        raise BrokerError("Respuesta inválida del broker: formato inesperado")
    return valor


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
        """Devuelve el JSON de una respuesta 2xx (None si no hay cuerpo).

        Solo 2xx es éxito: httpx no sigue redirecciones, así que una 3xx llega tal cual
        y debe tratarse como fallo, no como confirmación.
        """
        try:
            resp = await self._client.request(method, PREFIJO + ruta, **kwargs)
        except httpx.TransportError as e:
            raise BrokerError(
                f"No se pudo contactar con el broker: {e.__class__.__name__}"
            ) from e
        if not 200 <= resp.status_code < 300:
            raise BrokerError(
                f"Broker {resp.status_code}: {_detalle(resp)}", resp.status_code
            )
        if resp.status_code == 204 or not resp.content:
            return None
        try:
            return resp.json()
        except ValueError:
            # Sin volcar el cuerpo: puede ser HTML arbitrario de un proxy.
            raise BrokerError(
                f"Respuesta inválida del broker ({resp.status_code}): no es JSON",
                resp.status_code,
            ) from None

    async def listar_canales(self) -> list[dict]:
        canales = _exigir(await self._request("GET", "/channels"), list)
        for c in canales:
            _exigir(c, dict, ("id", "name", "agentes"))
        return canales

    async def crear_canal(self, name: str) -> dict:
        r = await self._request("POST", "/channels", json={"name": name})
        return _exigir(r, dict, ("id", "name"))

    async def unirse(self, canal: str, nombre: str) -> str:
        r = await self._request(
            "POST", "/join", json={"canal": canal, "nombre": nombre}
        )
        return _texto(_exigir(r, dict, ("nombre_asignado",))["nombre_asignado"])

    async def salir(self, canal: str, nombre: str) -> None:
        await self._request("POST", "/leave", json={"canal": canal, "nombre": nombre})

    async def enviar(self, canal: str, de: str, para: str, body: str) -> str:
        r = await self._request(
            "POST",
            "/messages",
            json={"canal": canal, "de": de, "para": para, "body": body},
        )
        return _texto(_exigir(r, dict, ("id",))["id"])

    async def acusar(self, message_id: str, nombre: str) -> dict:
        # El id lo aporta el agente: se codifica para que no pueda alterar la ruta.
        r = await self._request(
            "POST",
            f"/messages/{quote(message_id, safe='')}/ack",
            json={"nombre": nombre},
        )
        return _exigir(r, dict, ("acuse_id", "emisor_original", "canal", "era_mensaje"))

    async def responder(
        self, canal: str, de: str, para: str, in_reply_to: str, body: str
    ) -> str:
        r = await self._request(
            "POST",
            f"/messages/{quote(in_reply_to, safe='')}/reply",
            json={"canal": canal, "de": de, "para": para, "body": body},
        )
        return _texto(_exigir(r, dict, ("id",))["id"])
