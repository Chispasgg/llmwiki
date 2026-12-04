-- Migration 025: añade columna params (jsonb) a curator_settings.
-- Modo hosted únicamente. Sin BEGIN/COMMIT (el runner envuelve en transacción).
--
-- Almacena los parámetros de ajuste del LLM (temperature, max_tokens, etc.)
-- configurados por el superadmin a través de la UI de proveedores.
-- DEFAULT '{}' garantiza que las filas existentes tengan un valor válido.

ALTER TABLE curator_settings
    ADD COLUMN IF NOT EXISTS params jsonb NOT NULL DEFAULT '{}';
