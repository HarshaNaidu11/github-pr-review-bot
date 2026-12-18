from dataclasses import dataclass
import os


@dataclass(frozen=True)
class Settings:
    webhook_secret: str
    database_url: str = "sqlite:///./reviewbot.db"
    max_webhook_bytes: int = 25 * 1024 * 1024
    github_app_id: str = ""
    github_private_key_path: str = ""
    github_token: str = ""
    redis_url: str = "redis://localhost:6379/0"
    dashboard_token: str = ""
    publish_reviews: bool = False
    llm_base_url: str = "https://api.openai.com/v1"
    llm_api_key: str = ""
    llm_model: str = ""
    embedding_model: str = ""
    input_cost_per_million: float = 0.0
    output_cost_per_million: float = 0.0
    embedding_cost_per_million: float = 0.0
    max_files: int = 20
    max_repo_files: int = 40
    max_comments: int = 5
    max_prompt_chars: int = 24000
    max_output_tokens: int = 1200

    @classmethod
    def from_env(cls) -> "Settings":
        secret = os.environ.get("GITHUB_WEBHOOK_SECRET", "")
        if not secret:
            raise RuntimeError("GITHUB_WEBHOOK_SECRET is required")
        gemini_key = os.getenv("GEMINI_API_KEY", "")
        return cls(
            webhook_secret=secret,
            database_url=os.getenv("DATABASE_URL", cls.database_url),
            github_app_id=os.getenv("GITHUB_APP_ID", ""),
            github_private_key_path=os.getenv("GITHUB_PRIVATE_KEY_PATH", ""),
            github_token=os.getenv("GITHUB_TOKEN", ""),
            redis_url=os.getenv("REDIS_URL", cls.redis_url),
            dashboard_token=os.getenv("DASHBOARD_TOKEN", ""),
            publish_reviews=os.getenv("PUBLISH_REVIEWS", "false").lower() == "true",
            llm_base_url=os.getenv("LLM_BASE_URL", cls.llm_base_url),
            llm_api_key=os.getenv("LLM_API_KEY", "") or gemini_key,
            llm_model=os.getenv("LLM_MODEL", ""),
            embedding_model=os.getenv("EMBEDDING_MODEL", ""),
            input_cost_per_million=float(os.getenv("LLM_INPUT_COST_PER_MILLION", "0")),
            output_cost_per_million=float(os.getenv("LLM_OUTPUT_COST_PER_MILLION", "0")),
            embedding_cost_per_million=float(os.getenv("EMBEDDING_COST_PER_MILLION", "0")),
            max_output_tokens=int(os.getenv("MAX_OUTPUT_TOKENS", str(cls.max_output_tokens))),
        )
