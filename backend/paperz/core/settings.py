"""Process configuration, read from ``PAPERZ_*`` environment variables (and ``.env``).

Runtime-tunable settings (exploration depth, queue concurrency, ...) live in the ``settings``
database table instead; see ``paperz.contracts.domain.SettingKey``.
"""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="PAPERZ_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    env: Literal["dev", "test", "prod"] = "dev"
    log_level: str = "INFO"

    database_url: str = "postgresql+asyncpg://paperz:paperz@localhost:5432/paperz"
    blob_dir: Path = Path("./data/blobs")

    # Sent to Crossref (polite pool), Unpaywall, NCBI and in the User-Agent (design §13.2).
    contact_email: str | None = None
    # Secrets: server-side only, never logged or sent to the frontend (design §13.1).
    s2_api_key: SecretStr | None = None
    ncbi_api_key: SecretStr | None = None

    # Dev/E2E only (T12a): when set, ``create_http_client`` routes EVERY outbound request
    # (source clients and PDF downloads alike) to this mock-sources service, e.g.
    # ``http://localhost:8099``. Never set it in production.
    http_mock_url: str | None = None

    # PDF parsing (design §6.4). The GROBID and LLM clients do not go through
    # ``create_http_client``; E2E points these at the mock service instead.
    grobid_url: str = "http://localhost:8070"

    # LLM provider (design §12). Models per task live in the ``settings`` table
    # (``SettingKey.LLM_MODELS``). The key is a secret like ``s2_api_key``.
    mistral_api_key: SecretStr | None = None
    # Dev/E2E only: OpenAI/Mistral-compatible base URL that replaces the provider's, e.g.
    # ``http://mock:8099/llm/v1``. Never set it in production.
    llm_api_base: str | None = None


@lru_cache
def get_settings() -> Settings:
    return Settings()
