"""Settings from the environment (and .env). See .env.example."""

from __future__ import annotations

from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql://backtrack_admin:backtrack@localhost:5432/shop"
    reader_database_url: str = "postgresql://backtrack_reader:reader@localhost:5432/shop"
    llm_base_url: str = Field("http://localhost:11434/v1", alias="BACKTRACK_LLM_BASE_URL")
    llm_api_key: str = Field("", alias="BACKTRACK_LLM_API_KEY")
    llm_model: str = Field("qwen2.5:7b-instruct", alias="BACKTRACK_LLM_MODEL")


@lru_cache
def get_settings() -> Settings:
    return Settings()
