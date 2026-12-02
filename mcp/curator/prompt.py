"""Composición del prompt del curador a partir de ficheros editables.

El prompt se construye en cada pase concatenando el texto base con las
optimizaciones del usuario (si existen y no están vacías). El hash resultante
se guarda en cada propuesta como `prompt_version` para trazabilidad.
"""

import hashlib
import os
import re

# Elimina bloques <!-- ... --> (incluidos los multilínea) antes de evaluar
# si las optimizaciones aportan contenido real al prompt.
_HTML_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)


def _strip_html_comments(text: str) -> str:
    """Elimina todos los bloques de comentario HTML del texto."""
    return _HTML_COMMENT_RE.sub("", text)


def compose_prompt(prompt_dir: str) -> tuple[str, str]:
    """Compone el prompt del sistema a partir de los ficheros del directorio dado.

    Lee `prompt.base.md` y, si existe con contenido no-comentario, concatena
    también `optimizations.md`. Los bloques HTML <!-- ... --> en las
    optimizaciones se ignoran tanto para el hash como para el texto enviado al
    LLM, de modo que el fichero puede contener cabeceras explicativas sin
    contaminar el prompt.

    Args:
        prompt_dir: Ruta al directorio que contiene los ficheros del prompt
                    (típicamente el valor de CURATOR_PROMPT_DIR).

    Returns:
        Tupla (system_text, prompt_version) donde `prompt_version` es una
        cadena hexadecimal de 12 caracteres.

    Raises:
        FileNotFoundError: Si `prompt.base.md` no existe en `prompt_dir`.
    """
    base_path = os.path.join(prompt_dir, "prompt.base.md")
    opts_path = os.path.join(prompt_dir, "optimizations.md")

    with open(base_path, encoding="utf-8") as f:
        base_text = f.read()

    # Las optimizaciones son opcionales. Se eliminan los comentarios HTML antes
    # de comprobar si queda contenido real; si no queda nada (o el fichero no
    # existe), se compone solo con el texto base.
    opts_text = ""
    if os.path.exists(opts_path):
        with open(opts_path, encoding="utf-8") as f:
            raw = f.read()
        opts_text = _strip_html_comments(raw).strip()

    system_text = base_text if not opts_text else base_text + "\n" + opts_text

    prompt_version = hashlib.sha256(system_text.encode("utf-8")).hexdigest()[:12]

    return system_text, prompt_version
