"""Central configuration loaded from environment / .env (12-factor)."""

from __future__ import annotations

from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

PROVIDER_DEFAULTS: dict[str, dict[str, str]] = {
    "anthropic": {"model": "claude-opus-5-5", "base_url": ""},
    "openai": {"model": "gpt-5", "base_url": ""},
    "gemini": {
        "model": "gemini-2.5-pro",
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai/",
    },
    "groq": {"model": "openai/gpt-oss-120b", "base_url": "https://api.groq.com/openai/v1"},
    "deepseek": {"model": "deepseek-chat", "base_url": "https://api.deepseek.com/v1"},
    "ollama": {"model": "llama3.1", "base_url": "http://localhost:11434/v1"},
    "openai_compatible": {"model": "", "base_url": ""},
}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # LLM
    llm_provider: str = ""
    llm_model: str = ""
    llm_api_key: str = ""
    anthropic_api_key: str = ""
    openai_api_key: str = ""
    gemini_api_key: str = ""
    groq_api_key: str = ""
    llm_base_url: str = ""
    llm_effort: str = "high"
    llm_max_tokens: int = 16000
    llm_timeout_seconds: float = 300

    # Judge (evals)
    judge_provider: str = ""
    judge_model: str = ""
    judge_api_key: str = ""

    # Agent
    agent_max_tool_iterations: int = Field(default=8, ge=1, le=30)
    knowledge_dir: str = "knowledge"

    # Tools
    prometheus_url: str = ""
    tool_linters_enabled: bool = True
    actions_execution_enabled: bool = False

    # API
    rate_limit_per_minute: int = 30
    cors_origins: str = ""  # same-origin UI needs none; set explicit origins (cookies => no "*")
    serve_ui: bool = True  # false on AWS: CloudFront serves the page from S3 and only /v1/* reaches the app

    # Sessions / cache
    redis_url: str = ""
    session_ttl_seconds: int = 86400

    # Database (Postgres). Either DATABASE_URL, or the parts (ECS/RDS injects the password separately).
    database_url: str = ""
    db_host: str = ""
    db_port: int = 5432
    db_name: str = "seniorops"
    db_user: str = "seniorops"
    db_password: str = ""
    db_pool_size: int = 5

    # Auth (Google sign-in only)
    app_secret_key: str = ""
    google_client_id: str = ""
    google_client_secret: str = ""
    public_base_url: str = "http://localhost:8000"
    admin_emails: str = ""
    auth_token_ttl_hours: int = 168
    cookie_secure: bool = False
    signup_enabled: bool = True
    signups_per_ip_per_hour: int = 5
    daily_message_limit: int = 100

    # Uploads (S3; S3_ENDPOINT_URL only for local S3 (SeaweedFS))
    s3_bucket: str = ""
    s3_endpoint_url: str = ""
    s3_region: str = "us-east-1"
    max_upload_mb: int = 20
    user_storage_limit_mb: int = 500
    max_attachment_chars: int = 30000
    history_rebuild_messages: int = 40

    log_level: str = "INFO"

    @property
    def database_url_resolved(self) -> str:
        if self.database_url:
            return self.database_url
        if self.db_host:
            from urllib.parse import quote

            return (
                f"postgresql+asyncpg://{quote(self.db_user)}:{quote(self.db_password)}"
                f"@{self.db_host}:{self.db_port}/{self.db_name}"
            )
        return ""

    @property
    def admin_email_set(self) -> set[str]:
        return {e.strip().lower() for e in self.admin_emails.split(",") if e.strip()}

    def resolve_provider(self) -> str:
        """Explicit LLM_PROVIDER wins; otherwise infer from whichever key is present."""
        if self.llm_provider:
            return self.llm_provider.lower().strip()
        for provider, key in (
            ("anthropic", self.anthropic_api_key),
            ("openai", self.openai_api_key),
            ("gemini", self.gemini_api_key),
            ("groq", self.groq_api_key),
        ):
            if key:
                return provider
        if self.llm_api_key:
            return _guess_provider_from_key(self.llm_api_key)
        if self.llm_base_url:
            return "openai_compatible"
        return ""

    def resolve_api_key(self, provider: str) -> str:
        specific = {
            "anthropic": self.anthropic_api_key,
            "openai": self.openai_api_key,
            "gemini": self.gemini_api_key,
            "groq": self.groq_api_key,
        }.get(provider, "")
        return self.llm_api_key or specific or ("ollama" if provider == "ollama" else "")

    def resolve_model(self, provider: str) -> str:
        return self.llm_model or PROVIDER_DEFAULTS.get(provider, {}).get("model", "")

    def resolve_base_url(self, provider: str) -> str:
        return self.llm_base_url or PROVIDER_DEFAULTS.get(provider, {}).get("base_url", "")


def _guess_provider_from_key(key: str) -> str:
    if key.startswith("sk-ant-"):
        return "anthropic"
    if key.startswith("gsk_"):
        return "groq"
    if key.startswith("AIza"):
        return "gemini"
    return "openai"


@lru_cache
def get_settings() -> Settings:
    return Settings()
