-- Migration 027: tablas del broker de mensajería entre agentes (ENJAMBRE).
-- Modo hosted únicamente. Sin BEGIN/COMMIT (el runner envuelve en transacción).
-- Puramente aditiva: solo CREATE ... IF NOT EXISTS e INSERT ... ON CONFLICT.
-- No toca ninguna tabla existente (se aplica sobre la BD de producción).
--
-- Crea cuatro tablas:
--   broker_channels  — canal de mensajería (uno por proyecto)
--   broker_agents    — agentes unidos a un canal y su presencia
--   broker_messages  — mensajes dirigidos, acuses y respuestas
--   broker_settings  — configuración singleton editable en caliente

-- ── broker_channels ─────────────────────────────────────────────────────────
CREATE TABLE IF NOT EXISTS broker_channels (
    id         uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    name       text NOT NULL UNIQUE,
    created_at timestamptz NOT NULL DEFAULT now()
);

-- ── broker_agents ───────────────────────────────────────────────────────────
-- Un agente pertenece a un canal; el nombre es único dentro del canal.
-- Presente = left_at IS NULL y last_listen_at dentro de presence_timeout_seconds.
CREATE TABLE IF NOT EXISTS broker_agents (
    id             uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    channel_id     uuid NOT NULL REFERENCES broker_channels(id) ON DELETE CASCADE,
    name           text NOT NULL,
    joined_at      timestamptz NOT NULL DEFAULT now(),

    -- Última vez que el agente abrió/mantuvo su escucha SSE.
    last_listen_at timestamptz,

    -- NULL mientras el agente sigue en el canal.
    left_at        timestamptz,

    -- Token de la escucha activa: una nueva escucha lo sustituye y cierra la anterior.
    listen_token   uuid,

    CONSTRAINT uq_broker_agents_channel_name UNIQUE (channel_id, name)
);

-- ── broker_messages ─────────────────────────────────────────────────────────
-- from_agent/to_agent son nombres (texto) dentro del canal, no FKs: el mensaje
-- debe sobrevivir a que el agente salga hasta su acuse o caducidad.
CREATE TABLE IF NOT EXISTS broker_messages (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    channel_id  uuid NOT NULL REFERENCES broker_channels(id) ON DELETE CASCADE,
    from_agent  text NOT NULL,
    to_agent    text NOT NULL,
    body        text NOT NULL,

    -- mensaje → enviado por un agente; acuse → confirmación de lectura;
    -- respuesta → contestación del destinatario al emisor;
    -- caducado → aviso del sistema al emisor de un mensaje que caducó sin acusar.
    kind        text NOT NULL DEFAULT 'mensaje'
                    CHECK (kind IN ('mensaje','acuse','respuesta','caducado')),

    -- Id del mensaje original (sin FK: el original se borra al acusarlo).
    in_reply_to uuid,

    created_at  timestamptz NOT NULL DEFAULT now(),
    expires_at  timestamptz NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_broker_messages_to_agent
    ON broker_messages (to_agent);
CREATE INDEX IF NOT EXISTS idx_broker_messages_channel
    ON broker_messages (channel_id);
-- Para el barrido de caducidad.
CREATE INDEX IF NOT EXISTS idx_broker_messages_expires_at
    ON broker_messages (expires_at);

-- ── broker_settings ─────────────────────────────────────────────────────────
-- Tabla singleton (id int PK CHECK (id = 1) fuerza una sola fila).
-- Valores efectivos en caliente; los defaults reflejan BROKER_* de config.py.
CREATE TABLE IF NOT EXISTS broker_settings (
    id                       int PRIMARY KEY DEFAULT 1 CHECK (id = 1),
    msg_expiry_seconds       int NOT NULL,
    channel_cleanup_seconds  int NOT NULL,
    presence_timeout_seconds int NOT NULL,
    heartbeat_seconds        int NOT NULL,
    max_body_bytes           int NOT NULL,
    updated_at               timestamptz NOT NULL DEFAULT now()
);

-- Fila semilla (6 h, 24 h, 15 min, 20 s, 64 KB).
INSERT INTO broker_settings (
    id, msg_expiry_seconds, channel_cleanup_seconds,
    presence_timeout_seconds, heartbeat_seconds, max_body_bytes
) VALUES (1, 21600, 86400, 900, 20, 65536)
ON CONFLICT (id) DO NOTHING;

-- ── Notificación de mensajes nuevos ─────────────────────────────────────────
-- Cada INSERT en broker_messages (mensaje, acuse o respuesta) emite un NOTIFY que
-- despierta a las escuchas SSE de TODOS los workers del API. El payload solo lleva
-- a quién va dirigido; el contenido se lee de la tabla. El canal 'broker_msg' debe
-- coincidir con NOTIFY_CHANNEL en api/services/broker/stream.py.
CREATE OR REPLACE FUNCTION broker_notify_message() RETURNS trigger AS $$
BEGIN
    PERFORM pg_notify(
        'broker_msg',
        json_build_object('channel_id', NEW.channel_id, 'to_agent', NEW.to_agent)::text
    );
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_broker_messages_notify ON broker_messages;
CREATE TRIGGER trg_broker_messages_notify
    AFTER INSERT ON broker_messages
    FOR EACH ROW EXECUTE FUNCTION broker_notify_message();
