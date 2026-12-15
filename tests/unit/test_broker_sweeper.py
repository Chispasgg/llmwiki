"""Tests del bucle sweep_loop (sin BD): barrer simulado."""

import asyncio

import pytest
from services.broker import sweeper


async def _esperar(cond, plazo=3.0):
    fin = asyncio.get_running_loop().time() + plazo
    while asyncio.get_running_loop().time() < fin:
        if cond():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("condición no cumplida")


async def test_repite_el_barrido_y_sobrevive_a_los_errores(monkeypatch):
    llamadas = []

    async def fake_barrer(pool):
        llamadas.append(pool)
        if len(llamadas) == 1:
            raise RuntimeError("fallo transitorio")
        return {"mensajes_caducados": 0, "canales_eliminados": 0}

    monkeypatch.setattr(sweeper, "barrer", fake_barrer)
    task = asyncio.create_task(sweeper.sweep_loop("pool", 0.01))
    await _esperar(lambda: len(llamadas) >= 3)  # tras el fallo sigue barriendo
    assert not task.done()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task  # apagado limpio: la cancelación se propaga, no se traga


async def test_respeta_el_intervalo(monkeypatch):
    llamadas = []

    async def fake_barrer(pool):
        llamadas.append(1)
        return {"mensajes_caducados": 0, "canales_eliminados": 0}

    monkeypatch.setattr(sweeper, "barrer", fake_barrer)
    task = asyncio.create_task(sweeper.sweep_loop("pool", 60))
    await _esperar(lambda: len(llamadas) == 1)
    await asyncio.sleep(0.2)
    assert len(llamadas) == 1  # el siguiente barrido es dentro de 60 s
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
