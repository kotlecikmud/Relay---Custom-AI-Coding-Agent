import os
from pathlib import Path
from pydantic_settings import BaseSettings

class Settings(BaseSettings):
    app_env: str = "development"
    app_host: str = "0.0.0.0"
    app_port: int = 8000
    debug: bool = True
    secret_key: str = "agent-secret-key-salt-32-chars-long"

    # Paths
    base_dir: Path = Path(__file__).resolve().parent.parent.parent
    data_dir: Path = Path("./data")
    database_url: str = "sqlite:///./data/database/agent.db"
    workspaces_dir: Path = Path("./data/workspaces")
    logs_dir: Path = Path("./data/logs")

    # Providers Defaults
    default_provider: str = "mock"
    anthropic_api_key: str | None = None
    openai_api_key: str | None = None
    gemini_api_key: str | None = None
    groq_api_key: str | None = None
    
    groq_base_url: str = "https://api.groq.com/openai/v1"
    ollama_base_url: str = "http://localhost:11434"
    vllm_base_url: str = "http://localhost:8000/v1"
    lmstudio_base_url: str = "http://localhost:1234/v1"

    # Ollama: context window requested per call. Ollama's own default (2048-4096 tokens) silently truncates the
    # system prompt + tool list, which makes models behave like a plain chatbot instead of an agent.
    ollama_num_ctx: int = 16384
    ollama_keep_alive: str = "30m"

    # Ghidra integration (can also be configured in Settings -> Ghidra)
    ghidra_install_dir: str = ""
    ghidra_python: str = ""
    ghidra_max_heap_mb: int = 2048

    class Config:
        env_file = ".env"
        extra = "allow"

settings = Settings()

# Ensure directories exist
settings.data_dir.mkdir(parents=True, exist_ok=True)
(settings.data_dir / "database").mkdir(parents=True, exist_ok=True)
settings.workspaces_dir.mkdir(parents=True, exist_ok=True)
settings.logs_dir.mkdir(parents=True, exist_ok=True)
