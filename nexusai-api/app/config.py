"""Settings, read from environment variables.

The variable names are the same ones the Express backend uses (MONGODB_URI,
JWT_SECRET, CLIENT_URL ...), so the same Render environment can serve both.
`NODE_ENV` is accepted as an alias for `APP_ENV` for the same reason.
"""

from functools import lru_cache

from pydantic import AliasChoices, Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", case_sensitive=False)

    app_env: str = Field("development", validation_alias=AliasChoices("APP_ENV", "NODE_ENV"))
    port: int = 5000
    log_level: str | None = None
    client_url: str = "http://localhost:5173"

    mongodb_uri: str = "mongodb://localhost:27017/nexusai"
    # Mongoose uses the database named in the URI, or "test" when there is none.
    # Keep that default so the API reads the same data the Express backend wrote.
    mongodb_default_db: str = "test"

    jwt_secret: str = ""
    jwt_expires_in: str = "7d"

    groq_api_key: str = ""
    news_api_key: str = ""
    news_ai_model: str = ""
    agent_model: str = ""
    agent_fallback_model: str = ""
    google_tts_api_key: str = ""
    google_translate_api_key: str = ""

    firebase_project_id: str = ""
    firebase_client_email: str = ""
    firebase_private_key: str = ""

    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_pass: str = ""
    smtp_from: str = ""

    @property
    def is_production(self) -> bool:
        return self.app_env.lower() == "production"

    @property
    def effective_log_level(self) -> str:
        return (self.log_level or ("info" if self.is_production else "debug")).upper()

    @model_validator(mode="after")
    def _require_secrets_in_production(self) -> "Settings":
        # Fail at start-up with a clear message instead of signing tokens with an empty key.
        if self.is_production and not self.jwt_secret:
            raise ValueError("JWT_SECRET must be set when APP_ENV/NODE_ENV is 'production'")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
