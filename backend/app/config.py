from __future__ import annotations

from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    # HubSpot
    hubspot_access_token: str = ""

    # Database (SQLite)
    database_url: str = "sqlite:///data/hubspot.db"

    # Sync intervals (seconds)
    sync_interval_deals: int = 600         # 10분
    sync_interval_contacts: int = 600      # 10분
    sync_interval_companies: int = 3600    # 1시간
    sync_interval_meetings: int = 3600     # 1시간
    sync_interval_calls: int = 3600        # 1시간

    # HubSpot API
    hubspot_base_url: str = "https://api.hubapi.com"
    hubspot_page_size: int = 100

    # Slack
    slack_webhook_url: str = ""

    # Backup
    backup_retention_days: int = 7

    # Auth
    jwt_secret_key: str = "hubspot-dashboard-secret-key-change-me"
    jwt_expire_hours: int = 72

    model_config = {"env_file": ".env", "env_file_encoding": "utf-8"}


settings = Settings()
