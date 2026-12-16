"""Process configuration, read from ``PAPERZ_*`` environment variables (and ``.env``).

Runtime-tunable settings (queue concurrency, LLM models, ...) live in the ``settings``
database table instead; see ``paperz.contracts.domain.SettingKey``.
"""

import json
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

#: Default allowed Hosts of the MCP endpoint (``/api/v1/mcp``): local development only —
#: both the bare host and any port. A deployment on another host name must list it in
#: ``PAPERZ_MCP_ALLOWED_HOSTS``.
DEFAULT_MCP_ALLOWED_HOSTS: list[str] = [
    "localhost:*",
    "localhost",
    "127.0.0.1:*",
    "127.0.0.1",
    "[::1]:*",
    "[::1]",
]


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

    # Dev/E2E only: when set, ``create_http_client`` routes EVERY outbound request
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

    # The MCP server (POST /api/v1/mcp): the Host values allowed on that endpoint (DNS-rebinding
    # protection), each "host" or "host:*" (any port). Browsers are not expected there, but an
    # Origin header, when present, must match one of these hosts too. The default allows local
    # development only; set the public host in production, e.g. ``["paperz.example.com"]``.
    # The env value is not JSON-decoded (NoDecode): an empty value means the default, a
    # comma-separated list ("paperz.example.com, localhost:*") and a JSON list
    # (``["paperz.example.com"]``) are both accepted.
    mcp_allowed_hosts: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: list(DEFAULT_MCP_ALLOWED_HOSTS)
    )

    @field_validator("mcp_allowed_hosts", mode="before")
    @classmethod
    def _parse_mcp_allowed_hosts(cls, value: Any) -> Any:
        if not isinstance(value, str):
            return value
        text = value.strip()
        if not text:
            return list(DEFAULT_MCP_ALLOWED_HOSTS)
        if text.startswith("["):
            try:
                parsed = json.loads(text)
            except ValueError:
                parsed = None
            if isinstance(parsed, list):
                # an empty JSON list would 421 every MCP request: treat it like an empty value
                return parsed or list(DEFAULT_MCP_ALLOWED_HOSTS)
        hosts = [part.strip() for part in text.split(",") if part.strip()]
        return hosts or list(DEFAULT_MCP_ALLOWED_HOSTS)


@lru_cache
def get_settings() -> Settings:
    return Settings()
