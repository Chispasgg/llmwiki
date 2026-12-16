import pytest
from config import ConfigError, load_config


def test_valores_por_defecto():
    c = load_config({})
    assert c.broker_url == "http://127.0.0.1:1502"
    assert c.nombre is None and c.canal is None
    assert c.entrega == "escucha"
    assert c.http_timeout == 10.0


def test_lee_el_entorno():
    c = load_config(
        {
            "ENJAMBRE_BROKER_URL": "https://broker.lan:8443/",
            "ENJAMBRE_NOMBRE": " ana ",
            "ENJAMBRE_ENTREGA": "canal",
            "ENJAMBRE_CANAL": "proy",
            "ENJAMBRE_HTTP_TIMEOUT": "2.5",
        }
    )
    assert c.broker_url == "https://broker.lan:8443"  # sin barra final
    assert (c.nombre, c.entrega, c.canal, c.http_timeout) == (
        "ana",
        "canal",
        "proy",
        2.5,
    )


def test_vacios_cuentan_como_no_definidos():
    c = load_config(
        {"ENJAMBRE_NOMBRE": "  ", "ENJAMBRE_CANAL": "", "ENJAMBRE_BROKER_URL": ""}
    )
    assert c.nombre is None and c.canal is None
    assert c.broker_url == "http://127.0.0.1:1502"


@pytest.mark.parametrize(
    "env,campo",
    [
        ({"ENJAMBRE_BROKER_URL": "ftp://x"}, "ENJAMBRE_BROKER_URL"),
        ({"ENJAMBRE_BROKER_URL": "http://"}, "ENJAMBRE_BROKER_URL"),
        ({"ENJAMBRE_BROKER_URL": "sin-esquema"}, "ENJAMBRE_BROKER_URL"),
        ({"ENJAMBRE_ENTREGA": "otro"}, "ENJAMBRE_ENTREGA"),
        ({"ENJAMBRE_HTTP_TIMEOUT": "abc"}, "ENJAMBRE_HTTP_TIMEOUT"),
        ({"ENJAMBRE_HTTP_TIMEOUT": "0"}, "ENJAMBRE_HTTP_TIMEOUT"),
        ({"ENJAMBRE_HTTP_TIMEOUT": "-1"}, "ENJAMBRE_HTTP_TIMEOUT"),
        ({"ENJAMBRE_HTTP_TIMEOUT": "inf"}, "ENJAMBRE_HTTP_TIMEOUT"),
        ({"ENJAMBRE_HTTP_TIMEOUT": "nan"}, "ENJAMBRE_HTTP_TIMEOUT"),
    ],
)
def test_invalidos_fallan_nombrando_la_clave(env, campo):
    with pytest.raises(ConfigError, match=campo):
        load_config(env)


@pytest.mark.parametrize(
    "url",
    ["ftp://usuario:clave-secreta@host", "http://", "usuario:clave-secreta@host:8080"],
)
def test_el_error_de_url_no_reproduce_el_valor(url):
    with pytest.raises(ConfigError) as exc:
        load_config({"ENJAMBRE_BROKER_URL": url})
    mensaje = str(exc.value)
    assert "ENJAMBRE_BROKER_URL" in mensaje
    assert "clave-secreta" not in mensaje and url not in mensaje


@pytest.mark.parametrize(
    "url",
    ["http://usuario:clave-secreta@[::1", "http://usuario:clave-secreta@[no-ip]:80"],
)
def test_url_que_hace_fallar_el_parseo_no_filtra_el_valor(url):
    with pytest.raises(ConfigError) as exc:
        load_config({"ENJAMBRE_BROKER_URL": url})
    assert "clave-secreta" not in str(exc.value)
    assert exc.value.__cause__ is None and exc.value.__suppress_context__


def test_claves_de_escucha_por_defecto_y_validadas():
    c = load_config({})
    assert (c.reconexion_segundos, c.stream_timeout) == (2.0, 90.0)
    c = load_config(
        {"ENJAMBRE_RECONEXION_SEGUNDOS": "0.5", "ENJAMBRE_STREAM_TIMEOUT": "30"}
    )
    assert (c.reconexion_segundos, c.stream_timeout) == (0.5, 30.0)


@pytest.mark.parametrize(
    "campo", ["ENJAMBRE_RECONEXION_SEGUNDOS", "ENJAMBRE_STREAM_TIMEOUT"]
)
@pytest.mark.parametrize("valor", ["0", "-1", "inf", "nan", "abc"])
def test_claves_de_escucha_invalidas_nombran_el_campo(campo, valor):
    with pytest.raises(ConfigError, match=campo):
        load_config({campo: valor})


@pytest.mark.parametrize(
    "url",
    [
        "localhost:1503",
        "127.0.0.1:1502",
        "http://:80",
        "http://host:abc",
        "http://host:0",
        "//host",
    ],
)
def test_urls_estructuralmente_invalidas_fallan_al_arrancar(url):
    with pytest.raises(ConfigError, match="ENJAMBRE_BROKER_URL"):
        load_config({"ENJAMBRE_BROKER_URL": url})


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1:1502",
        "https://broker.lan",
        "http://[::1]:8000",
        "http://host.invalido.lan:1502/",
    ],
)
def test_urls_validas_aunque_el_host_no_exista(url):
    # Un host inexistente o caído es transitorio (se reintenta), no estructural.
    assert load_config({"ENJAMBRE_BROKER_URL": url}).broker_url.startswith("http")


def test_ventana_ids_por_defecto_y_validada():
    assert load_config({}).ventana_ids == 1024
    assert load_config({"ENJAMBRE_CANAL_VENTANA_IDS": "16"}).ventana_ids == 16
    for malo in ("0", "-3", "abc", "1.5"):
        with pytest.raises(ConfigError, match="ENJAMBRE_CANAL_VENTANA_IDS"):
            load_config({"ENJAMBRE_CANAL_VENTANA_IDS": malo})
