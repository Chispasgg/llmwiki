-- Migration 024: tablas del curador de coherencia de la wiki.
-- Modo hosted únicamente. Sin BEGIN/COMMIT (el runner envuelve en transacción).
--
-- Crea tres tablas:
--   curation_proposals   — una propuesta de edición por documento (pending/approved)
--   curation_watermark   — marca de agua para el pase incremental por KB
--   curator_settings     — configuración singleton del curador (superadmin)

-- ── curation_proposals ──────────────────────────────────────────────────────
-- Una propuesta de curación representa un diff propuesto (proposed_content +
-- hunks) generado por el curador LLM. Un humano con acceso editor+ la aprueba
-- o rechaza. Solo se aplica cuando status = 'applied' (lo hace apply_curation).
CREATE TABLE IF NOT EXISTS curation_proposals (
    id               uuid PRIMARY KEY DEFAULT gen_random_uuid(),

    -- KB a la que pertenece el documento (autorización y filtro por KB).
    kb_id            uuid NOT NULL REFERENCES knowledge_bases(id) ON DELETE CASCADE,

    -- Documento que se propone modificar.
    document_id      uuid NOT NULL REFERENCES documents(id)       ON DELETE CASCADE,

    -- Estado del ciclo de vida de la propuesta.
    -- pending  → recién generada, pendiente de revisión.
    -- approved → aprobada por un editor; en cola para aplicarse.
    -- rejected → rechazada por un editor; terminal.
    -- stale    → la página cambió desde que se generó (CAS version ≠ base_version); terminal.
    -- applied  → aplicada con éxito (snapshot en document_history); terminal.
    status           text NOT NULL DEFAULT 'pending'
                         CHECK (status IN ('pending','approved','rejected','stale','applied')),

    -- Contenido completo propuesto del documento (artefacto canónico de aplicación).
    -- Los hunks se guardan solo para mostrar el diff; la unidad de escritura es
    -- proposed_content completo aplicado por apply_curation de forma atómica.
    proposed_content text NOT NULL,

    -- [{old_text, new_text, category}] — solo para visualización del diff.
    hunks            jsonb NOT NULL DEFAULT '[]',

    -- Motivo en lenguaje natural.
    rationale        text,

    -- Categoría dominante: normalize | dedup | crosslink | contradiction | merge.
    category         text,

    -- Versión del documento cuando se generó la propuesta.
    -- apply_curation compara con la versión actual (CAS) para detectar deriva.
    base_version     int  NOT NULL,

    -- Provenance del LLM que generó la propuesta.
    provider         text,
    model            text,
    prompt_version   text,

    created_at       timestamptz NOT NULL DEFAULT now(),
    decided_at       timestamptz,
    decided_by       uuid REFERENCES users(id) ON DELETE SET NULL
);

-- Índice de acceso más habitual: listar propuestas pendientes de una KB.
CREATE INDEX IF NOT EXISTS idx_curation_proposals_kb_status
    ON curation_proposals (kb_id, status);

-- Índice único parcial: impide tener dos propuestas abiertas (pending o approved)
-- para el mismo documento. El curador salta documentos con propuesta abierta;
-- approve/reject protegen la transición solo desde 'pending'.
CREATE UNIQUE INDEX IF NOT EXISTS uq_open_proposal
    ON curation_proposals (document_id)
    WHERE status IN ('pending', 'approved');

-- ── curation_watermark ──────────────────────────────────────────────────────
-- Registra el instante hasta el que se ha curado cada KB.
-- El bucle _curator_loop usa last_curated_at para el pase incremental:
-- solo procesa documentos con updated_at > last_curated_at.
CREATE TABLE IF NOT EXISTS curation_watermark (
    kb_id           uuid PRIMARY KEY REFERENCES knowledge_bases(id) ON DELETE CASCADE,
    last_curated_at timestamptz NOT NULL
);

-- ── curator_settings ────────────────────────────────────────────────────────
-- Tabla singleton (id BOOLEAN PK CHECK (id) fuerza una sola fila).
-- Contiene la configuración editable por el superadmin desde la interfaz web.
-- Los valores vacíos ('') indican "usar el valor de la variable de entorno".
CREATE TABLE IF NOT EXISTS curator_settings (
    -- Solo puede existir la fila id = true.
    id               boolean PRIMARY KEY DEFAULT true CHECK (id),

    enabled          boolean     NOT NULL DEFAULT false,
    interval_minutes int         NOT NULL DEFAULT 120 CHECK (interval_minutes > 0),

    -- Proveedor y modelo LLM. Vacíos → fallback a env (CURATOR_PROVIDER, CURATOR_MODEL).
    provider         text        NOT NULL DEFAULT '',
    model            text        NOT NULL DEFAULT '',
    base_url         text        NOT NULL DEFAULT '',

    -- api_key almacenada en BD (vacío → usa CURATOR_API_KEY del env).
    -- NUNCA exponer en respuestas HTTP.
    api_key          text        NOT NULL DEFAULT '',

    updated_at       timestamptz NOT NULL DEFAULT now(),
    updated_by       uuid REFERENCES users(id) ON DELETE SET NULL
);

-- Fila semilla con valores por defecto (deshabilitado).
-- Los valores vacíos provocan que el sistema caiga a las variables de entorno.
INSERT INTO curator_settings (id, enabled, interval_minutes, provider, model, base_url, api_key)
    VALUES (true, false, 120, '', '', '', '')
    ON CONFLICT DO NOTHING;
