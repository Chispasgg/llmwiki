"""Composición del prompt del curador a partir de ficheros editables.

El prompt se construye en cada pase concatenando el texto base con las
optimizaciones del usuario (si existen y no están vacías). El hash resultante
se guarda en cada propuesta como `prompt_version` para trazabilidad.
"""

import hashlib
import os


def compose_prompt(prompt_dir: str) -> tuple[str, str]:
    """Compone el prompt del sistema a partir de los ficheros del directorio dado.

    Lee `prompt.base.md` y, si existe y no está vacío, `optimizations.md`.
    Devuelve el texto compuesto y un hash corto (sha256[:12]) que actúa como
    versión del prompt para provenance de las propuestas.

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

    # Las optimizaciones son opcionales; si el fichero no existe o está vacío
    # (solo espacios/newlines), se compone solo con el texto base.
    opts_text = ""
    if os.path.exists(opts_path):
        with open(opts_path, encoding="utf-8") as f:
            opts_text = f.read().strip()

    system_text = base_text if not opts_text else base_text + "\n" + opts_text

    prompt_version = hashlib.sha256(system_text.encode("utf-8")).hexdigest()[:12]

    return system_text, prompt_version
