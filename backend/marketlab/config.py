"""Server configuration. Everything here comes from the environment, `.env` or the OS keyring; none of the
secret values is ever sent to the browser."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import AliasChoices, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[2]
KEYRING_SERVICE = "marketlab-groww"
CREDENTIAL_FIELDS = ("groww_api_key", "groww_api_secret", "groww_totp_token", "groww_totp_secret", "groww_access_token")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=ROOT / ".env", env_prefix="MARKETLAB_", extra="ignore", populate_by_name=True
    )

    # Groww credentials (names without the MARKETLAB_ prefix)
    groww_auth_method: str = Field("auto", validation_alias=AliasChoices("GROWW_AUTH_METHOD", "groww_auth_method"))
    groww_api_key: SecretStr | None = Field(None, validation_alias=AliasChoices("GROWW_API_KEY", "groww_api_key"))
    groww_api_secret: SecretStr | None = Field(
        None, validation_alias=AliasChoices("GROWW_API_SECRET", "groww_api_secret")
    )
    groww_totp_token: SecretStr | None = Field(
        None, validation_alias=AliasChoices("GROWW_TOTP_TOKEN", "groww_totp_token")
    )
    groww_totp_secret: SecretStr | None = Field(
        None, validation_alias=AliasChoices("GROWW_TOTP_SECRET", "groww_totp_secret")
    )
    groww_access_token: SecretStr | None = Field(
        None, validation_alias=AliasChoices("GROWW_ACCESS_TOKEN", "groww_access_token")
    )

    mode: str = "live"  # live | demo; can also be switched from the app
    host: str = "127.0.0.1"
    port: int = 8000
    data_dir: Path = ROOT / "data"
    database_url: str | None = None  # e.g. postgresql+psycopg://user:pass@host/marketlab
    frontend_dir: Path = ROOT / "frontend" / "dist"
    app_password: SecretStr | None = None  # required when the server listens beyond this machine
    allowed_hosts: str = "localhost,127.0.0.1,[::1]"  # comma separated host names the app answers to
    enable_trading: bool = False  # server-side master switch for real orders
    log_level: str = "INFO"

    @property
    def db_url(self) -> str:
        return self.database_url or f"sqlite:///{self.data_dir / 'marketlab.db'}"

    def secret(self, field: str) -> str | None:
        """A credential from the environment, else from the OS keyring."""
        value = getattr(self, field)
        if value is not None and value.get_secret_value().strip():
            return value.get_secret_value().strip()
        try:
            import keyring

            return keyring.get_password(KEYRING_SERVICE, field) or None
        except Exception:  # no keyring backend on this machine
            return None


@lru_cache
def get_settings() -> Settings:
    return Settings()
