from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "Fulfillment Lead Intelligence API"
    app_version: str = "0.1.0"
    app_env: str = "local"
    log_level: str = "INFO"
    legacy_api_admin_only: bool = False

    database_url: str
    db_pool_size: int = 5
    db_max_overflow: int = 10
    db_pool_timeout: int = 5

    redis_url: str = "redis://redis:6379/0"
    worker_poll_timeout_seconds: int = 2
    worker_scheduler_interval_seconds: int = 30
    worker_max_job_attempts: int = 3
    worker_concurrency: int = 5

    dataforseo_base_url: str = "https://api.dataforseo.com"
    dataforseo_login: str | None = None
    dataforseo_password: str | None = None
    dataforseo_timeout_seconds: float = 60.0
    dataforseo_max_retries: int = 2

    hubspot_base_url: str = "https://api.hubapi.com"
    hubspot_access_token: str | None = None
    hubspot_timeout_seconds: float = 15.0

    app_encryption_key: str | None = None

    stripe_api_base_url: str = "https://api.stripe.com"
    stripe_secret_key: str | None = None
    stripe_webhook_secret: str | None = None
    stripe_price_pro_monthly: str | None = None
    stripe_price_agency_monthly: str | None = None
    stripe_price_credits_100: str | None = None
    stripe_pro_monthly_credits: int = 100
    stripe_agency_monthly_credits: int = 500
    agency_max_team_seats: int = 10

    public_base_url: str = "http://127.0.0.1:8000"
    smtp_host: str | None = None
    smtp_port: int = 587
    smtp_user: str | None = None
    smtp_password: str | None = None
    smtp_from: str = "noreply@fulfillment-leads.local"
    smtp_use_tls: bool = True
    smtp_use_ssl: bool = False
    smtp_timeout_seconds: float = 10.0


settings = Settings()