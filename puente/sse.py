"""Parser mínimo de Server-Sent Events (solo lo que emite el broker).

Acumula `id:` y `data:` hasta la línea en blanco que cierra el evento. Los comentarios
(líneas que empiezan por `:`, como el latido `: hb`) y los campos desconocidos se
descartan.
"""

from collections.abc import AsyncIterator
from dataclasses import dataclass


@dataclass(frozen=True)
class EventoSSE:
    id: str | None
    data: str | None  # None: bloque sin `data:` (p. ej. solo un `id:`)


def _valor(linea: str, campo: str) -> str:
    # Regla del estándar: se quita un único espacio inicial tras los dos puntos.
    valor = linea[len(campo) + 1 :]
    return valor[1:] if valor.startswith(" ") else valor


async def eventos_sse(lineas: AsyncIterator[str]) -> AsyncIterator[EventoSSE]:
    """Convierte un flujo de líneas en eventos. Un bloque sin cerrar al terminar el
    flujo (conexión cortada a mitad) se descarta: no es un evento completo."""
    id_: str | None = None
    datos: list[str] = []
    async for linea in lineas:
        linea = linea.rstrip("\r")
        if linea == "":
            # `data:` vacío no es un mensaje: equivale a no tener datos.
            texto = "\n".join(datos) or None
            if id_ is not None or texto is not None:
                yield EventoSSE(id_, texto)
            id_, datos = None, []
        elif linea.startswith(":"):
            continue  # comentario / latido
        elif linea.startswith("id:"):
            id_ = _valor(linea, "id")
        elif linea.startswith("data:"):
            datos.append(_valor(linea, "data"))
