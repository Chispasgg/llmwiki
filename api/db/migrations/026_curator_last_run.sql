-- Persiste el momento de la última ejecución real del curador.
-- NULL significa «nunca ha corrido». Solo se sella cuando la pasada
-- se ejecuta de verdad (habilitado + LLM disponible).
ALTER TABLE curator_settings
    ADD COLUMN IF NOT EXISTS last_run_at timestamptz;
