-- T-015: asegura que el CHECK de broker_messages.kind admite 'caducado' también en
-- BDs donde 027 ya se aplicó con el CHECK anterior (027 solo lo aplica al crear la
-- tabla). En una BD fresca es un no-op funcional. Idempotente.
ALTER TABLE broker_messages DROP CONSTRAINT IF EXISTS broker_messages_kind_check;
ALTER TABLE broker_messages ADD CONSTRAINT broker_messages_kind_check
    CHECK (kind IN ('mensaje','acuse','respuesta','caducado'));
