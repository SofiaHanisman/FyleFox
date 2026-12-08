from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

# backend/.env, regardless of the directory the app or a script is started from.
ENV_FILE = Path(__file__).resolve().parents[2] / ".env"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ENV_FILE, env_file_encoding="utf-8", extra="ignore")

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

    # Activates plans without payment until a payment provider is integrated.
    mock_plan_checkout: bool = True

    # Prototype: accounts without a subscription get the top plan for their account type
    # (homeowners: Project Pass, landlords: Landlord Pro). Set to false once billing is live.
    prototype_full_access: bool = True

    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.5-flash-lite"

    # Mock object storage for supplier documents: files are kept on local disk until cloud storage is added.
    object_storage_dir: Path = Path(__file__).resolve().parents[2] / "var" / "object-storage"
    # Shown to customers in the data processing summary; set to the real hosting region.
    data_region: str = "UK or EU (to be confirmed for this deployment)"

    @property
    def cors_origins_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
