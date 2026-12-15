"""Cierre de pools en `hosted_lifespan` (startup/hosted.py), sin BD ni servidor.

`asyncpg.create_pool` y las dependencias de arranque se sustituyen por dobles; el
lifespan real se conduce como context manager con una app falsa.
"""

import asyncio
from types import SimpleNamespace

import asyncpg
import pytest
from config import settings
from startup.hosted import hosted_lifespan


class SpyPool:
    def __init__(self, name, events, hang_on_close=False):
        self.name, self.events, self.hang_on_close = name, events, hang_on_close

    async def close(self):
        if self.hang_on_close:
            await asyncio.sleep(60)  # escucha SSE viva que no devuelve su conexión
        self.events.append(("close", self.name))

    def terminate(self):
        self.events.append(("terminate", self.name))


class _Dummy:
    def __init__(self, *a, **k):
        pass


@pytest.fixture
def entorno(monkeypatch):
    """Parchea todo lo que el arranque tocaría fuera de los pools. Devuelve `events`."""
    events = []
    cfg = {"creados": 0, "fallar_en": None, "colgar_broker": False}

    async def create_pool(*a, **k):
        cfg["creados"] += 1
        if cfg["fallar_en"] == cfg["creados"]:
            raise RuntimeError("no se pudo crear el pool")
        if cfg["creados"] == 1:
            return SpyPool("principal", events)
        return SpyPool("broker", events, hang_on_close=cfg["colgar_broker"])

    async def noop(*a, **k):
        return None

    async def listener(*a, **k):
        return asyncio.create_task(asyncio.sleep(60))

    monkeypatch.setattr(asyncpg, "create_pool", create_pool)
    import db.migrations.run as run
    import infra.auth.server as auth
    import infra.storage.server as storage
    import infra.tus as tus
    import routes.ws as ws
    import services.hosted as hosted
    import services.latex_templates as latex
    import services.ocr as ocr

    monkeypatch.setattr(run, "run_migrations", noop)
    monkeypatch.setattr(auth, "CookieSessionAuthProvider", _Dummy)
    monkeypatch.setattr(storage, "ServerStorageService", _Dummy)
    monkeypatch.setattr(ocr, "OCRService", _Dummy)
    monkeypatch.setattr(hosted, "HostedServiceFactory", _Dummy)
    monkeypatch.setattr(ws, "setup_listener", listener)
    monkeypatch.setattr(tus, "cleanup_stale_uploads", lambda: asyncio.sleep(60))
    monkeypatch.setattr(latex, "sync_latex_templates", noop)
    monkeypatch.setattr(settings, "BROKER_SWEEP_INTERVAL_SECONDS", 0)
    monkeypatch.setattr(settings, "OLLAMA_URL", "")
    monkeypatch.setattr(settings, "BROKER_POOL_CLOSE_TIMEOUT", 0.2)
    return SimpleNamespace(events=events, cfg=cfg)


def _app():
    return SimpleNamespace(state=SimpleNamespace())


async def test_cierre_normal_en_orden_inverso(entorno):
    app = _app()
    async with hosted_lifespan(app):
        assert app.state.pool.name == "principal"
        assert app.state.broker_pool.name == "broker"
    assert entorno.events == [("close", "broker"), ("close", "principal")]


async def test_fallo_al_crear_el_segundo_pool_cierra_el_principal(entorno):
    entorno.cfg["fallar_en"] = 2
    with pytest.raises(RuntimeError, match="no se pudo crear"):
        async with hosted_lifespan(_app()):
            pytest.fail("no debe llegar al yield")
    assert entorno.events == [("close", "principal")]


async def test_excepcion_en_el_yield_cierra_ambos(entorno):
    with pytest.raises(ValueError, match="fallo de la aplicación"):
        async with hosted_lifespan(_app()):
            raise ValueError("fallo de la aplicación")
    assert entorno.events == [("close", "broker"), ("close", "principal")]


async def test_el_principal_se_cierra_aunque_el_dedicado_agote_el_plazo(entorno):
    entorno.cfg["colgar_broker"] = True

    async def ciclo():
        async with hosted_lifespan(_app()):
            pass

    # Con plazo: sin cierre acotado el close() colgado bloquearía el apagado.
    await asyncio.wait_for(ciclo(), 5)
    assert entorno.events == [("terminate", "broker"), ("close", "principal")]


class _EstadoQueFalla:
    """app.state que rechaza publicar un atributo concreto."""

    def __init__(self, atributo):
        object.__setattr__(self, "_atributo", atributo)

    def __setattr__(self, name, value):
        if name == self._atributo:
            raise RuntimeError(f"no se pudo publicar {name}")
        object.__setattr__(self, name, value)


@pytest.mark.parametrize(
    "atributo,esperado",
    [
        ("pool", [("close", "principal")]),
        ("broker_pool", [("close", "broker"), ("close", "principal")]),
    ],
)
async def test_el_cierre_se_registra_antes_de_publicar_en_app_state(
    entorno, atributo, esperado
):
    # Si publicar en app.state fallara, el pool ya creado debe cerrarse igualmente.
    app = SimpleNamespace(state=_EstadoQueFalla(atributo))
    with pytest.raises(RuntimeError, match="no se pudo publicar"):
        async with hosted_lifespan(app):
            pytest.fail("no debe llegar al yield")
    assert entorno.events == esperado
