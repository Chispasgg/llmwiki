"""Tests para curator/prompt.py — composición del prompt editable del curador.

No requiere pool ni base de datos: opera solo con ficheros en un directorio
temporal (tmp_path de pytest) o con los ficheros reales del repo.
"""

from pathlib import Path

from curator.prompt import compose_prompt

# Ruta al directorio de config del curador dentro del repo llmwiki/, derivada
# de la ubicación de este fichero (mcp/tests/ → mcp/ → llmwiki/ → config/curator).
_REPO_PROMPT_DIR = Path(__file__).resolve().parent.parent.parent / "config" / "curator"


# ---------------------------------------------------------------------------
# test_compose_concatenates_base_and_optimizations
# ---------------------------------------------------------------------------


def test_compose_concatenates_base_and_optimizations(tmp_path: Path):
    """El texto compuesto contiene el contenido del base y el de las optimizaciones.

    Nombre del cambio en producción que lo haría fallar: eliminar la lectura de
    optimizations.md o no concatenar su contenido al texto base.
    """
    base = tmp_path / "prompt.base.md"
    opts = tmp_path / "optimizations.md"
    base.write_text("BASE CONTENT\n")
    opts.write_text("EXTRA RULES\n")

    system_text, prompt_version = compose_prompt(str(tmp_path))

    assert "BASE CONTENT" in system_text
    assert "EXTRA RULES" in system_text
    # prompt_version debe ser un hash corto de 12 caracteres hexadecimales
    assert len(prompt_version) == 12
    assert all(c in "0123456789abcdef" for c in prompt_version)


# ---------------------------------------------------------------------------
# test_prompt_version_changes_with_optimizations
# ---------------------------------------------------------------------------


def test_prompt_version_changes_with_optimizations(tmp_path: Path):
    """Añadir optimizaciones cambia el prompt_version.

    Nombre del cambio en producción que lo haría fallar: calcular el hash solo
    sobre el texto base, ignorando las optimizaciones.
    """
    base = tmp_path / "prompt.base.md"
    base.write_text("BASE CONTENT\n")

    # Sin optimizations.md → solo base
    _, version_without = compose_prompt(str(tmp_path))

    # Con optimizations.md con contenido → base + optimizaciones
    opts = tmp_path / "optimizations.md"
    opts.write_text("EXTRA RULES\n")
    _, version_with = compose_prompt(str(tmp_path))

    assert version_without != version_with


# ---------------------------------------------------------------------------
# Cobertura extra: optimizations vacío cae a base solo (misma version)
# ---------------------------------------------------------------------------


def test_empty_optimizations_treated_as_no_optimizations(tmp_path: Path):
    """Un optimizations.md vacío (o solo espacios) no altera el texto compuesto.

    Nombre del cambio en producción que lo haría fallar: concatenar siempre el
    contenido del fichero, incluido cuando está vacío, cambiando el hash.
    """
    base = tmp_path / "prompt.base.md"
    base.write_text("BASE CONTENT\n")
    _, version_no_file = compose_prompt(str(tmp_path))

    opts = tmp_path / "optimizations.md"
    opts.write_text("   \n\n  ")  # solo espacios / newlines
    _, version_empty_file = compose_prompt(str(tmp_path))

    assert version_no_file == version_empty_file


# ---------------------------------------------------------------------------
# Integración: ficheros reales del repo (blinda la ubicación correcta)
# ---------------------------------------------------------------------------


def test_compose_with_real_repo_files():
    """compose_prompt funciona sobre los ficheros reales de config/curator/.

    Blinda que prompt.base.md existe en la ubicación correcta del repo
    (llmwiki/config/curator/) y que produce un system_text y prompt_version
    no vacíos. No depende del CWD: usa una ruta derivada de __file__.
    """
    prompt_dir = str(_REPO_PROMPT_DIR)

    system_text, prompt_version = compose_prompt(prompt_dir)

    assert len(system_text) > 0, "system_text no debe estar vacío"
    assert len(prompt_version) == 12
    assert all(c in "0123456789abcdef" for c in prompt_version)
    # El texto base contiene al menos las secciones clave
    assert "proposed_content" in system_text
    assert "hunks" in system_text
