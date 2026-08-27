import pathlib

from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = pathlib.Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(BASE_DIR / ".env"), env_file_encoding="utf-8", extra="ignore"
    )

    APP_NAME: str = "HeadHunter AI"
    APP_SECRET_KEY: str = "dev-secret-change-me"

    # --- OpenRouter ---
    # Keep this unset in source control. Set it in the shell or in the project .env file.
    OPENROUTER_API_KEY: str = ""
    OPENAI_API_KEY: str = ""  # compatibility alias used by some SDKs
    OPENROUTER_BASE_URL: str = "https://openrouter.ai/api/v1"
    OPENROUTER_MODEL: str = "openrouter/auto"
    LLM_TIMEOUT_SECONDS: int = 90
    LLM_MAX_RETRIES: int = 1  # corrective retry on schema validation failure

    @property
    def openrouter_api_key_value(self) -> str:
        return (self.OPENROUTER_API_KEY or self.OPENAI_API_KEY or "").strip()

    # --- Embeddings ---
    EMBEDDING_MODEL: str = "sentence-transformers/all-MiniLM-L6-v2"

    # --- Vector store ---
    QDRANT_URL: str = "http://localhost:6333"
    QDRANT_COLLECTION: str = "candidates"
    VECTOR_FALLBACK_DB: str = ""  # defaults to var/vectors.db

    # --- Relational DB ---
    DATABASE_URL: str = ""  # defaults to sqlite:///var/app.db

    # --- Search ---
    SEARCH_TOP_K: int = 50
    SEARCH_CANDIDATE_POOL: int = 200  # candidates fetched before filtering/ranking

    # --- Scoring weights (must sum to 100) ---
    W_SEMANTIC: int = 40
    W_SKILL: int = 30
    W_EXPERIENCE: int = 30

    MAX_UPLOAD_MB: int = 16

    # --- Airtable import (same env var names as hrportal so .env copies over) ---
    AIRTABLE_API_KEY: str = ""
    AIRTABLE_BASE_ID: str = ""
    AIRTABLE_CANDIDATES_TABLE: str = "tbl27yVjEBcpA31fM"
    AUTO_IMPORT: bool = True  # background poller pulls new/changed records automatically
    AIRTABLE_SYNC_INTERVAL: int = 15  # seconds between Airtable polls
    # Actual column names in the production base (override via env if base changes)
    AIR_NAME: str = "Name"
    AIR_EMAIL: str = "email"
    AIR_PHONE: str = "Contact"
    AIR_JOB_TITLE: str = "Job Title"
    AIR_LOCATION: str = "City"
    AIR_LINKEDIN: str = "Linkedin"
    AIR_SKILLS: str = "skills"
    AIR_YEARS_EXPERIENCE: str = "Experience"
    AIR_LAST_EMPLOYER: str = "Last Employer"
    AIR_RESUME: str = "Resume"
    AIR_STATUS: str = "status"
    AIR_FIELD_DOMAIN: str = "Field"

    # --- HR access ---
    HH_ADMIN_EMAIL: str = ""
    HH_ADMIN_PASSWORD: str = ""

    # --- Email verification (leave SMTP_HOST empty to log mails to var/mail.log) ---
    SMTP_HOST: str = ""
    SMTP_PORT: int = 587
    SMTP_USER: str = ""
    SMTP_PASSWORD: str = ""
    SMTP_FROM: str = ""  # defaults to SMTP_USER when empty
    APP_BASE_URL: str = "http://localhost:8000"
    VERIFY_TOKEN_MAX_AGE: int = 86400  # 24h

    # --- Maintenance mode: on = non-admin visitors see the maintenance page ---
    MAINTENANCE_MODE: str = "off"  # on | off

    @property
    def maintenance_on(self) -> bool:
        return self.MAINTENANCE_MODE.strip().lower() in {"on", "true", "1", "yes"}


settings = Settings()


def database_url() -> str:
    return settings.DATABASE_URL or f"sqlite:///{BASE_DIR / 'var' / 'app.db'}"


def fallback_vector_db() -> str:
    return settings.VECTOR_FALLBACK_DB or str(BASE_DIR / "var" / "vectors.db")
