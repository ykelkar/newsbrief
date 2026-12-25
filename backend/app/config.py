from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql://newsbrief:newsbrief@localhost:5432/newsbrief"

    embedding_provider: str = "fastembed"  # "fastembed" | "openai"
    embedding_model: str = "BAAI/bge-small-en-v1.5"
    openai_api_key: str | None = None

    cluster_similarity_threshold: float = 0.80
    cluster_window_hours: int = 48

    llm_provider: str = "ollama"
    llm_model: str = "qwen2.5:7b"
    ollama_url: str = "http://localhost:11434"

    # A story is summarized once it has this many independent sources.
    summary_min_sources: int = 2
    # Re-summarize only on material change: at least this many new independent
    # sources, or 50% more articles (and 3+ more), and at least this many hours
    # since the last version.
    summary_resummarize_new_sources: int = 2
    summary_min_hours_between_versions: int = 6
    # Max articles (one per ownership group) shown to the LLM per story.
    summary_max_articles: int = 12


settings = Settings()