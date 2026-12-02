from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

_ENV_FILE = Path(__file__).resolve().parent.parent / ".env"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=str(_ENV_FILE), extra="ignore")

    MODE: str = "local"  # "local" or "hosted"
    WORKSPACE_PATH: str = "."

    DATABASE_URL: str = ""
    VOYAGE_API_KEY: str = ""
    TURBOPUFFER_API_KEY: str = ""
    EMBEDDING_MODEL: str = "bge-m3"
    EMBEDDING_DIM: int = 1024
    OLLAMA_URL: str = ""  # vacío => search_chunks solo léxico
    # Presupuesto de contexto para el batch-read (aprox. en tokens; ~4 chars/token).
    # 30000 tokens ≈ 120_000 chars = comportamiento previo.
    READ_MAX_TOKENS: int = 30000
    AWS_ACCESS_KEY_ID: str = ""
    AWS_SECRET_ACCESS_KEY: str = ""
    AWS_REGION: str = "us-east-1"
    S3_BUCKET: str = "supavault-documents"
    LOGFIRE_TOKEN: str = ""
    STAGE: str = "dev"
    APP_URL: str = "http://localhost:3000"
    API_URL: str = "http://localhost:8000"
    MCP_URL: str = "http://localhost:1501"
    SENTRY_DSN: str = ""
    SERVER_FILES_ROOT: str = "/home/ubuntu/wiki/files"
    LINT_INTERVAL_MINUTES: int = 360  # bucle programado del linter; 0 desactiva
    LINT_CONFIG_DIR: str = "config/lint"
    # --- Curador de coherencia ---
    CURATOR_ENABLED: bool = False
    CURATOR_PROVIDER: str = ""
    CURATOR_API_URL: str = ""
    CURATOR_MODEL: str = ""
    CURATOR_API_KEY: str = ""
    CURATOR_INTERVAL_MINUTES: int = 120
    CURATOR_PROMPT_DIR: str = "config/curator"
    # Timeouts y límites del cliente LLM (T-004)
    CURATOR_LLM_CONNECT_TIMEOUT: float = 10.0  # s para establecer la conexión TCP
    CURATOR_LLM_READ_TIMEOUT: float = 120.0  # s para leer la respuesta completa
    CURATOR_LLM_MAX_TOKENS: int = 4096  # máximo de tokens de salida (Anthropic)
    CURATOR_QUERY_CONTENT_CHARS: int = (
        200  # extracto máximo del contenido para la query de relacionadas
    )


settings = Settings()
