from sse import EventoSSE, eventos_sse


async def _lineas(*ls):
    for linea in ls:
        yield linea


async def _eventos(*ls):
    return [e async for e in eventos_sse(_lineas(*ls))]


async def test_evento_con_id_y_data():
    assert await _eventos("id: abc", 'data: {"x": 1}', "") == [
        EventoSSE("abc", '{"x": 1}')
    ]


async def test_los_comentarios_y_latidos_se_descartan():
    assert await _eventos(": hb", "", ": hb", "") == []
    assert await _eventos(": hb", "id: 1", "data: hola", ": otro", "") == [
        EventoSSE("1", "hola")
    ]


async def test_varias_lineas_data_se_unen_con_salto_de_linea():
    assert await _eventos("data: a", "data: b", "") == [EventoSSE(None, "a\nb")]


async def test_varios_eventos_en_orden():
    r = await _eventos("id: 1", "data: uno", "", ": hb", "", "id: 2", "data: dos", "")
    assert r == [EventoSSE("1", "uno"), EventoSSE("2", "dos")]


async def test_bloque_solo_con_id_se_entrega_sin_data():
    assert await _eventos("id: 9", "") == [EventoSSE("9", None)]


async def test_evento_sin_cerrar_al_cortarse_el_flujo_se_descarta():
    assert await _eventos("id: 1", "data: incompleto") == []


async def test_quita_solo_un_espacio_inicial_y_tolera_crlf():
    r = await _eventos("data:  dos espacios\r", "data:sin espacio\r", "\r")
    assert r == [EventoSSE(None, " dos espacios\nsin espacio")]


async def test_campos_desconocidos_se_ignoran():
    assert await _eventos("event: x", "retry: 5", "data: v", "") == [
        EventoSSE(None, "v")
    ]


async def test_lineas_en_blanco_sueltas_no_generan_eventos():
    assert await _eventos("", "", "") == []


async def test_data_vacio_no_es_un_mensaje():
    assert await _eventos("data:", "") == []
    assert await _eventos("data: ", "") == []
    assert await _eventos("data:", "data:", "") == [EventoSSE(None, "\n")]


async def test_data_vacio_con_id_solo_aporta_el_id():
    assert await _eventos("id: 5", "data:", "") == [EventoSSE("5", None)]
