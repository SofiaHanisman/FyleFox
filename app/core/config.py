from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

# backend/.env, regardless of the directory the app or a script is started from.
ENV_FILE = Path(__file__).resolve().parents[2] / ".env"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ENV_FILE, env_file_encoding="utf-8")

    # Comma-separated list, e.g. "http://localhost:5173,https://app.example.com"
    cors_origins: str = ""

    database_host: str = "localhost"
    database_port: int = 5432
    database_name: str = "postgres"
    database_user: str = "postgres"
    database_password: str = ""
    # "require" for hosted databases such as Supabase; "prefer" tries SSL then falls back.
    database_sslmode: str = "prefer"

    # JWT auth. JWT_SECRET is required: generate one with
    #   python -c "import secrets; print(secrets.token_urlsafe(64))"
    jwt_secret: str = ""
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 60 * 24

    # The token lives in an httpOnly cookie so frontend JavaScript can never read it.
    auth_cookie_name: str = "access_token"
    # Browsers treat http://localhost as secure, so this can stay true in development.
    cookie_secure: bool = True
    cookie_samesite: str = "lax"

    # Claude API (free quote summary). If ANTHROPIC_API_KEY is empty, the SDK falls back to
    # the environment or an `ant auth login` profile.
    anthropic_api_key: str = ""
    anthropic_model: str = "claude-opus-5-5"
    # low | medium | high | xhigh | max
    anthropic_effort: str = "medium"

    @property
    def cors_origins_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
