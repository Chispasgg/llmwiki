import math
from typing import Annotated, Literal

from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file="../.env", extra="ignore")

    MODE: Literal["local", "hosted"] = "local"
    WORKSPACE_PATH: str = "."

    DATABASE_URL: str = ""
    VOYAGE_API_KEY: str = ""
    TURBOPUFFER_API_KEY: str = ""
    EMBEDDING_MODEL: str = "bge-m3"
    EMBEDDING_DIM: int = 1024
    OLLAMA_URL: str = ""  # vacío => búsqueda semántica desactivada (léxico puro)
    EMBEDDING_JOB_INTERVAL_MINUTES: int = 2  # 0 desactiva el job de embeddings
    LOGFIRE_TOKEN: str = ""
    AWS_ACCESS_KEY_ID: str = ""
    AWS_SECRET_ACCESS_KEY: str = ""
    AWS_REGION: str = "us-east-1"
    S3_BUCKET: str = "supavault-documents"
    MISTRAL_API_KEY: str = ""
    PDF_BACKEND: str = "opendataloader"  # "opendataloader" or "mistral"
    STAGE: str = "dev"
    APP_URL: str = "http://localhost:3000"
    API_URL: str = "http://localhost:8000"

    QUOTA_MAX_PAGES: int = 500  # per-user page limit (free tier)
    QUOTA_MAX_PAGES_PER_DOC: int = 300  # max pages per single document
    QUOTA_MAX_STORAGE_BYTES: int = 1_073_741_824  # 1 GB per user
    MAX_UPLOAD_BYTES: int = 104_857_600  # 100 MB — límite por subida TUS

    CONVERTER_URL: str = ""
    CONVERTER_SECRET: str = ""

    GLOBAL_OCR_ENABLED: bool = True
    GLOBAL_MAX_PAGES: int = 1_000_000
    GLOBAL_MAX_USERS: int = 10_000

    SENTRY_DSN: str = ""
    ADMIN_USER_IDS: list[str] = []
    MISTRAL_OCR_URL: str = "https://api.mistral.ai/v1/ocr"
    WATCHER_MAX_HASH_BYTES: int = (
        100_000_000  # 100 MB — ficheros más grandes no se hashean
    )

    @model_validator(mode="after")
    def _validate_broker_pool(self):
        # Fallo al arrancar: con MAX < 2 ninguna escucha podría tener conexión
        # para sus consultas; con MIN > MAX asyncpg rechazaría el pool.
        if self.BROKER_POOL_MAX_SIZE < 2:
            raise ValueError("BROKER_POOL_MAX_SIZE debe ser >= 2")
        # 0 daría 503 con capacidad libre; inf/NaN quitarían el límite de espera.
        for name in ("BROKER_STREAM_ACQUIRE_TIMEOUT", "BROKER_POOL_CLOSE_TIMEOUT"):
            value = getattr(self, name)
            if not (math.isfinite(value) and value > 0):
                raise ValueError(f"{name} debe ser finito y mayor que 0")
        if not 0 <= self.BROKER_POOL_MIN_SIZE <= self.BROKER_POOL_MAX_SIZE:
            raise ValueError(
                "BROKER_POOL_MIN_SIZE debe estar entre 0 y BROKER_POOL_MAX_SIZE"
            )
        return self

    @field_validator("BROKER_TRUSTED_PROXIES", mode="after")
    @classmethod
    def _validate_trusted_proxies(cls, v):
        # Falla al arrancar ante una entrada que no es IP/CIDR (no en cada request).
        import ipaddress

        for entry in v:
            ipaddress.ip_network(entry, strict=False)
        return v

    @field_validator("ADMIN_USER_IDS", "BROKER_TRUSTED_PROXIES", mode="before")
    @classmethod
    def _parse_admin_ids(cls, v):
        # Soporta tanto JSON (["id1","id2"]) como CSV (id1,id2) en .env
        if isinstance(v, str):
            v = v.strip()
            if not v:
                return []
            if v.startswith("["):
                import json

                return json.loads(v)
            return [uid.strip() for uid in v.split(",") if uid.strip()]
        return v

    SERVER_FILES_ROOT: str = "/home/ubuntu/wiki/files"
    SERVER_DATA_ROOT: str = "/home/ubuntu/wiki/data"
    USAGE_LOG_FILE: str = ""  # absolute path to JSONL audit log; empty = disabled
    SESSION_EXPIRE_SECONDS: int = 86400
    COOKIE_SECURE: bool = False
    MCP_URL: str = "http://localhost:1501"

    ARGON2_TIME_COST: int = 3
    ARGON2_MEMORY_COST: int = 65536  # 64 MB — OWASP Argon2id minimum
    ARGON2_PARALLELISM: int = 4

    LATEX_TEMPLATE_PATH: str = "config/wiki-export.tex"
    LATEX_TEMPLATES_DIR: str = "/app/config/tex_templates"

    CURATOR_PROVIDERS_FILE: str = "config/curator/providers.yaml"
    CURATOR_MODELS_TIMEOUT: float = (
        10.0  # seconds; timeout for live model-list requests
    )

    # Broker de mensajería entre agentes. Los cinco primeros son los defaults de
    # broker_settings (valor efectivo editable en caliente); el último es solo de arranque.
    BROKER_MSG_EXPIRY_SECONDS: int = 21600  # caducidad de un mensaje sin acusar (6 h)
    BROKER_CHANNEL_CLEANUP_SECONDS: int = 86400  # canal sin presentes (24 h)
    BROKER_PRESENCE_TIMEOUT_SECONDS: int = 900  # sin escuchar => ausente (15 min)
    BROKER_HEARTBEAT_SECONDS: int = 20  # periodo del latido SSE
    BROKER_MAX_BODY_BYTES: int = 65536  # tamaño máximo del cuerpo de un mensaje (64 KB)
    BROKER_SWEEP_INTERVAL_SECONDS: int = 60  # periodo del barrido de caducidad/limpieza
    # Pool asyncpg dedicado a las escuchas SSE del broker (cada escucha retiene una
    # conexión mientras dura): aísla al broker del pool principal de la wiki. Cada
    # escucha necesita además una conexión libre para sus consultas, así que el
    # máximo debe ser >= 2 y el nº de escuchas simultáneas es como mucho MAX - 1.
    BROKER_POOL_MIN_SIZE: int = 1
    BROKER_POOL_MAX_SIZE: int = 20
    # Espera máxima (s) para conseguir conexión de escucha antes de responder 503.
    BROKER_STREAM_ACQUIRE_TIMEOUT: float = 2.0
    # Espera máxima (s) al cerrar el pool de escuchas al apagar; pasada, se termina a la fuerza.
    BROKER_POOL_CLOSE_TIMEOUT: float = 5.0
    # IPs/CIDR de proxies inversos de confianza (JSON o CSV). Solo si el peer TCP está
    # aquí se leen X-Forwarded-For para obtener el cliente real; vacío = nunca.
    # NoDecode: sin él pydantic-settings exige JSON en el entorno y rechaza CSV/vacío.
    BROKER_TRUSTED_PROXIES: Annotated[list[str], NoDecode] = []

    # Proveedor de generación de chat (vacío = chat deshabilitado).
    # Valores esperados: "" | "ollama" | "openai"
    CHAT_PROVIDER: str = ""
    CHAT_MODEL: str = ""
    CHAT_API_URL: str = ""  # si vacío y CHAT_PROVIDER=="ollama" → cae a OLLAMA_URL
    CHAT_API_KEY: str = ""  # solo para openai-compatible

    def _resolved_chat_url(self) -> str:
        """URL efectiva del proveedor de chat.

        Devuelve CHAT_API_URL si está definido; si no y el proveedor es ollama,
        cae a OLLAMA_URL; en cualquier otro caso devuelve cadena vacía.
        """
        if self.CHAT_API_URL:
            return self.CHAT_API_URL
        if self.CHAT_PROVIDER == "ollama":
            return self.OLLAMA_URL
        return ""

    @property
    def resolved_chat_url(self) -> str:
        """URL efectiva del proveedor de chat (para uso en CT-002+)."""
        return self._resolved_chat_url()

    @property
    def chat_enabled(self) -> bool:
        """True solo si provider, model y URL están todos definidos."""
        return bool(
            self.CHAT_PROVIDER and self.CHAT_MODEL and self._resolved_chat_url()
        )


settings = Settings()
