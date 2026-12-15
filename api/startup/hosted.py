"""Inicialización del modo hosted: Postgres + auth local + WebSocket."""

import asyncio
import logging
from contextlib import AsyncExitStack, asynccontextmanager

from fastapi import FastAPI

logger = logging.getLogger(__name__)


async def cerrar_pool_con_limite(pool, timeout: float) -> None:
    """Cierra un pool esperando como máximo `timeout` s a que se devuelvan sus
    conexiones; pasado el plazo lo termina a la fuerza (p. ej. una escucha SSE viva)."""
    try:
        await asyncio.wait_for(pool.close(), timeout=timeout)
    except (TimeoutError, asyncio.TimeoutError):
        logger.warning("pool no cerró en %ss; terminado a la fuerza", timeout)
        pool.terminate()


@asynccontextmanager
async def hosted_lifespan(app: FastAPI):
    """Lifespan para modo hosted: Postgres pool + auth local + storage local."""
    from config import settings
    from db.migrations.run import run_migrations
    from infra.auth.server import CookieSessionAuthProvider
    from services.hosted import HostedServiceFactory
    import asyncpg

    # Ejecutar migraciones en arranque
    await run_migrations(settings.DATABASE_URL)

    # Cierre garantizado en toda ruta (fallo de arranque, excepción en el yield o cierre
    # normal), en orden inverso a la creación: primero el pool del broker, al final el
    # principal, pase lo que pase con el dedicado. Para cada pool: crear -> registrar su
    # cierre -> publicarlo en app.state (así nada puede fallar entre creación y registro).
    async with AsyncExitStack() as stack:
        pool = await asyncpg.create_pool(settings.DATABASE_URL, min_size=2, max_size=10)
        stack.push_async_callback(pool.close)
        app.state.pool = pool
        # Pool dedicado a las escuchas SSE del broker: no compite con el de la wiki.
        broker_pool = await asyncpg.create_pool(
            settings.DATABASE_URL,
            min_size=settings.BROKER_POOL_MIN_SIZE,
            max_size=settings.BROKER_POOL_MAX_SIZE,
        )
        stack.push_async_callback(
            cerrar_pool_con_limite, broker_pool, settings.BROKER_POOL_CLOSE_TIMEOUT
        )
        app.state.broker_pool = broker_pool
        app.state.mode = "hosted"

        auth_provider = CookieSessionAuthProvider(pool)
        app.state.auth_provider = auth_provider
        app.state.s3_service = None

        from infra.storage.server import ServerStorageService

        storage = ServerStorageService(settings.SERVER_FILES_ROOT, settings.API_URL)
        app.state.storage_service = storage

        from services.ocr import OCRService

        app.state.ocr_service = OCRService(storage, pool)

        app.state.factory = HostedServiceFactory(pool, storage, None)

        from routes.ws import setup_listener

        listener_task = await setup_listener(settings.DATABASE_URL)

        from infra.tus import cleanup_stale_uploads

        cleanup_task = asyncio.create_task(cleanup_stale_uploads())

        from services.digest import run_digest_once

        async def _digest_loop():
            await asyncio.sleep(5 * 60)  # gracia inicial para no disparar al arrancar
            while True:
                try:
                    interval = await run_digest_once(pool, settings.APP_URL)
                except Exception:
                    logger.warning("digest cycle failed", exc_info=True)
                    interval = 60
                await asyncio.sleep(max(int(interval), 5) * 60)

        digest_task = asyncio.create_task(_digest_loop())

        embedding_task = None
        if settings.OLLAMA_URL and settings.EMBEDDING_JOB_INTERVAL_MINUTES > 0:
            from services.embeddings import run_embedding_batch

            async def _embedding_loop():
                await asyncio.sleep(60)  # gracia inicial
                while True:
                    try:
                        # drena los pendientes en este ciclo (backfill/regeneración rápidos)
                        while True:
                            stats = await run_embedding_batch(pool)
                            if stats["embedded"] == 0:
                                break
                            logger.info("embedding batch: %s", stats)
                    except Exception:
                        logger.warning("embedding cycle failed", exc_info=True)
                    await asyncio.sleep(settings.EMBEDDING_JOB_INTERVAL_MINUTES * 60)

            embedding_task = asyncio.create_task(_embedding_loop())

        from services.latex_templates import sync_latex_templates

        await sync_latex_templates(pool, settings.LATEX_TEMPLATES_DIR)

        # Barrido del broker (caducidad de mensajes y limpieza de canales); 0 lo desactiva.
        sweep_task = None
        if settings.BROKER_SWEEP_INTERVAL_SECONDS > 0:
            from services.broker.sweeper import sweep_loop

            sweep_task = asyncio.create_task(
                sweep_loop(pool, settings.BROKER_SWEEP_INTERVAL_SECONDS)
            )

        # try/finally: la tarea se cancela en toda ruta (fallo antes del yield, excepción al
        # reanudarlo o cierre normal); un lifespan que sale por excepción no llegaría al
        # código posterior al yield.
        try:
            logger.info(
                "Hosted mode started — auth: cookie-session, storage: ServerStorageService (T9)"
            )
            yield

            cleanup_task.cancel()
            listener_task.cancel()
            digest_task.cancel()
            try:
                await cleanup_task
            except asyncio.CancelledError:
                pass
            try:
                await listener_task
            except asyncio.CancelledError:
                pass
            try:
                await digest_task
            except asyncio.CancelledError:
                pass
            if embedding_task is not None:
                embedding_task.cancel()
                try:
                    await embedding_task
                except asyncio.CancelledError:
                    pass
        finally:
            if sweep_task is not None:
                sweep_task.cancel()
                try:
                    await sweep_task
                except asyncio.CancelledError:
                    pass
