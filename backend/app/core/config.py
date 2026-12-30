import unicodedata
from functools import lru_cache
from pathlib import Path
from typing import Literal, Self
from urllib.parse import quote

from pydantic import (
    BaseModel,
    ConfigDict,
    EmailStr,
    Field,
    HttpUrl,
    SecretStr,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, SettingsConfigDict

ENV_FILE = Path(__file__).resolve().parents[3] / "infra" / ".env"

MIN_PROD_SECRET_KEY_LENGTH = 32

RESERVED_EXAMPLE_DOMAINS = ("example.com", "example.net", "example.org", "example")


def _is_reserved_example_domain(address: str) -> bool:
    domain = address.rpartition("@")[2]
    return any(
        domain == reserved or domain.endswith(f".{reserved}")
        for reserved in RESERVED_EXAMPLE_DOMAINS
    )


def _as_origin(value: str, variable: str) -> str:
    url = HttpUrl(value)
    if url.path not in (None, "/") or url.query or url.fragment or url.username or url.password:
        raise ValueError(f"{variable} must be an origin: scheme://host[:port]")
    return str(url).rstrip("/")


class _Section(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, validate_default=True)


class AppSection(_Section):
    env: Literal["local", "ci", "prod"] = "local"
    name: str = "beloved_recipes"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    public_base_url: str = "http://localhost:8000"

    @field_validator("public_base_url")
    @classmethod
    def _origin_only(cls, value: str) -> str:
        return _as_origin(value, "APP__PUBLIC_BASE_URL")

    @property
    def is_prod(self) -> bool:
        return self.env == "prod"


class SessionSection(_Section):
    cookie_name: str = "session"
    cookie_secure: bool = False
    idle_ttl_seconds: int = Field(1_209_600, gt=0)
    absolute_ttl_seconds: int = Field(2_592_000, gt=0)
    operation_timeout_seconds: float = Field(1.0, gt=0)

    @model_validator(mode="after")
    def _validate_consistency(self) -> Self:
        if self.absolute_ttl_seconds < self.idle_ttl_seconds:
            raise ValueError(
                "SESSION__ABSOLUTE_TTL_SECONDS should be greater than "
                "or equal to SESSION__IDLE_TTL_SECONDS"
            )
        if (
            self.cookie_name.startswith("__Host-") or self.cookie_name.startswith("__Secure-")
        ) and not self.cookie_secure:
            raise ValueError(
                "SESSION__COOKIE_NAME with prefixes __Host- or __Secure- should be secure"
            )
        return self


class RateLimitSection(_Section):
    operation_timeout_seconds: float = Field(1.0, gt=0)


class TokenSection(_Section):
    operation_timeout_seconds: float = Field(1.0, gt=0)


class LoginStateSection(_Section):
    operation_timeout_seconds: float = Field(1.0, gt=0)


class GoogleSection(_Section):
    client_id: str
    client_secret: SecretStr


class MailSection(_Section):
    host: str = "127.0.0.1"
    port: int = 1025
    tls: Literal["tls", "none"] = "none"
    username: str | None = Field(None, min_length=1)
    password: SecretStr | None = Field(None, min_length=1)
    sender_name: str = Field("Beloved Recipes", min_length=1, max_length=100)
    sender_address: EmailStr = "no-reply@example.com"

    @field_validator("sender_name", mode="before")
    @classmethod
    def _validate_sender_name(cls, value: str) -> str:
        sender_name = value.strip()
        if any(unicodedata.category(c).startswith("C") for c in value):
            raise ValueError("MAIL__SENDER_NAME should not contain control_chars")
        return sender_name

    @model_validator(mode="after")
    def _validate_consistency(self) -> Self:
        if self.password is not None and self.username is None:
            raise ValueError("MAIL__USERNAME should not be empty")
        if self.username is not None and self.password is None:
            raise ValueError("MAIL__PASSWORD should not be empty")
        return self


class MailWorkerSection(_Section):
    poll_interval_seconds: float = Field(2.0, gt=0)
    batch_size: int = Field(10, gt=0)
    lease_seconds: float = Field(300.0, gt=0)


class ImageWorkerSection(_Section):
    poll_interval_seconds: float = Field(2.0, gt=0)
    batch_size: int = Field(1, gt=0)
    lease_seconds: float = Field(180.0, gt=0)


class DatabaseSection(_Section):
    host: str = "127.0.0.1"
    port: int = 5432
    user: str
    password: SecretStr
    name: str

    pool_size: int = 15
    max_overflow: int = 0
    pool_recycle_seconds: int = 1800
    statement_timeout_ms: int = 5_000
    idle_in_transaction_timeout_ms: int = 10_000

    @property
    def dsn(self) -> str:
        user = quote(self.user, safe="")
        password = quote(self.password.get_secret_value(), safe="")
        return f"postgresql+asyncpg://{user}:{password}@{self.host}:{self.port}/{self.name}"


class RedisSection(_Section):
    host: str = "127.0.0.1"
    port: int = 6379
    password: SecretStr
    db: int = 0
    socket_timeout_seconds: int = 2
    socket_connect_timeout_seconds: int = 2
    max_connections: int = 10
    pool_timeout_seconds: float = Field(1.0, gt=0)
    health_check_interval: int = 10

    @property
    def dsn(self) -> str:
        password = quote(self.password.get_secret_value(), safe="")
        return f"redis://:{password}@{self.host}:{self.port}/{self.db}"


class StorageSection(_Section):
    endpoint_url: str = "http://127.0.0.1:8333"
    public_endpoint_url: str = "http://localhost:8333"
    region: str = Field("us-east-1", min_length=1)
    bucket: str = Field("recipes", min_length=1)
    api_access_key: str | None = Field(None, min_length=1)
    api_secret_key: SecretStr | None = Field(None, min_length=1)
    worker_access_key: str | None = Field(None, min_length=1)
    worker_secret_key: SecretStr | None = Field(None, min_length=1)
    connect_timeout_seconds: float = Field(2.0, gt=0)
    read_timeout_seconds: float = Field(10.0, gt=0)

    @field_validator("endpoint_url")
    @classmethod
    def _validate_endpoint_url(cls, value: str) -> str:
        return _as_origin(value, "STORAGE__ENDPOINT_URL")

    @field_validator("public_endpoint_url")
    @classmethod
    def _validate_public_endpoint_url(cls, value: str) -> str:
        return _as_origin(value, "STORAGE__PUBLIC_ENDPOINT_URL")

    def require_api_credentials(self) -> tuple[str, SecretStr]:
        if self.api_access_key is None or self.api_secret_key is None:
            raise ValueError(
                "STORAGE__API_ACCESS_KEY and STORAGE__API_SECRET_KEY are required to start the API"
            )
        return self.api_access_key, self.api_secret_key

    def require_worker_credentials(self) -> tuple[str, SecretStr]:
        if self.worker_access_key is None or self.worker_secret_key is None:
            raise ValueError(
                "STORAGE__WORKER_ACCESS_KEY and STORAGE__WORKER_SECRET_KEY are required"
                " to start the image worker"
            )
        return self.worker_access_key, self.worker_secret_key


class MetricsSection(_Section):
    enabled: bool = True
    host: str = "127.0.0.1"
    api_port: int = 9100
    worker_port: int = 9101
    images_port: int = 9102


class TracingSection(_Section):
    enabled: bool = False
    endpoint: str = "http://127.0.0.1:4318/v1/traces"
    sample_ratio: float = Field(1.0, ge=0, le=1)

    @field_validator("endpoint")
    @classmethod
    def _without_secrets(cls, value: str) -> str:
        url = HttpUrl(value)
        if url.query or url.fragment or url.username or url.password:
            raise ValueError("TRACING__ENDPOINT must not carry credentials, a query or a fragment")
        return str(url)


class SecuritySection(_Section):
    secret_key: SecretStr


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=ENV_FILE,
        env_file_encoding="utf-8",
        env_nested_delimiter="__",
        extra="ignore",
        case_sensitive=False,
        frozen=True,
        env_ignore_empty=True,
        hide_input_in_errors=True,
    )

    app: AppSection = Field(default_factory=AppSection)
    db: DatabaseSection
    session: SessionSection = Field(default_factory=SessionSection)
    rate_limit: RateLimitSection = Field(default_factory=RateLimitSection)
    login_state: LoginStateSection = Field(default_factory=LoginStateSection)
    token: TokenSection = Field(default_factory=TokenSection)
    redis: RedisSection
    security: SecuritySection
    storage: StorageSection = Field(default_factory=StorageSection)
    google: GoogleSection
    mail: MailSection = Field(default_factory=MailSection)
    mail_worker: MailWorkerSection = Field(default_factory=MailWorkerSection)
    image_worker: ImageWorkerSection = Field(default_factory=ImageWorkerSection)
    metrics: MetricsSection = Field(default_factory=MetricsSection)
    tracing: TracingSection = Field(default_factory=TracingSection)

    @model_validator(mode="after")
    def _validate_prod_requirements(self) -> Self:
        if not self.app.is_prod:
            return self

        if not self.app.public_base_url.startswith("https://"):
            raise ValueError("APP__PUBLIC_BASE_URL should start with `https://`")
        if not self.storage.public_endpoint_url.startswith("https://"):
            raise ValueError("STORAGE__PUBLIC_ENDPOINT_URL should start with `https://`")
        secret_key = self.security.secret_key.get_secret_value()
        if len(secret_key) < MIN_PROD_SECRET_KEY_LENGTH:
            raise ValueError(
                f"SECURITY__SECRET_KEY is shorter than {MIN_PROD_SECRET_KEY_LENGTH} symbols"
            )
        if not self.session.cookie_secure:
            raise ValueError("SESSION__COOKIE_SECURE should be true")
        if not self.session.cookie_name.startswith("__Host-"):
            raise ValueError("SESSION__COOKIE_NAME should start with __Host- prefix")
        if self.mail.tls == "none":
            raise ValueError("MAIL__TLS should be tls")
        if _is_reserved_example_domain(self.mail.sender_address):
            raise ValueError("MAIL__SENDER_ADDRESS should not use a reserved example domain")
        return self


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
