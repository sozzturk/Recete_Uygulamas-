from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    app_env: str = "development"
    rule_provider: str = "db"  # "db" (stored rules, seeded from RULES_FILE), "json" or "mock"
    rules_file: str = "data/sample_rules.json"
    sut_service_enabled: bool = False
    sut_service_provider: str = "http"  # "http" or "mock" (development/test)
    sut_service_url: str = ""
    sut_service_timeout: float = 5.0
    sut_service_cache_ttl: float = 300.0  # seconds; 0 disables caching
    database_url: str = "sqlite:///./data/audit.db"  # empty value disables audit history
    sut_service_fail_open: bool = False  # True: continue with local rules if SUT is down

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8")


@lru_cache
def get_settings() -> Settings:
    return Settings()
