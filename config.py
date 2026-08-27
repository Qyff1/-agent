import os
from dotenv import load_dotenv

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
LOCAL_ENV_PATH = os.path.join(BASE_DIR, ".env")

# 先读取当前项目配置，再按需补充共享模型配置；当前项目同名变量优先。
load_dotenv(LOCAL_ENV_PATH)
SHARED_MODEL_ENV_PATH = os.getenv("MODEL_ENV_FILE", "").strip()
if SHARED_MODEL_ENV_PATH and os.path.isfile(SHARED_MODEL_ENV_PATH):
    load_dotenv(SHARED_MODEL_ENV_PATH, override=False)


def _first_env(*names: str, default: str = "") -> str:
    """按优先级读取第一个已配置且非空的环境变量。"""
    for name in names:
        value = os.getenv(name)
        if value is not None and value.strip():
            return value.strip()
    return default


def load_api_config(model_type: str = "openai"):
    """从 .env 环境变量加载 API 配置"""
    provider = _first_env("MODEL_PROVIDER", "REASONING_PROVIDER", default="openai-compatible")
    is_minimax = provider.lower() == "minimax"
    if is_minimax:
        api_key = _first_env("MINIMAX_API_KEY")
        base_url = _first_env("MINIMAX_BASE_URL", default="https://api.minimaxi.com/v1")
        model_name = _first_env("MINIMAX_MODEL", default="MiniMax-M3")
    else:
        api_key = _first_env("API_KEY")
        base_url = _first_env("BASE_URL")
        model_name = _first_env("MODEL_NAME")

    return {
        "provider": provider,
        "api_key": api_key,
        "base_url": base_url,
        "max_tokens": int(_first_env(
            "MAX_TOKENS",
            "MINIMAX_MAX_COMPLETION_TOKENS",
            default="1024",
        )),
        "model_name": model_name,
        "temperature": float(_first_env("TEMPERATURE", default="0")),
        "timeout": float(_first_env(
            "TIMEOUT",
            "MINIMAX_TIMEOUT_SECONDS",
            default="45",
        )),
        "max_retries": int(_first_env(
            "MAX_RETRIES",
            "MINIMAX_MAX_RETRIES",
            default="2",
        )),
        "retry_delay": float(os.getenv("RETRY_DELAY", "2.0")),
        "reasoning_split": is_minimax,
        "env_file": SHARED_MODEL_ENV_PATH or LOCAL_ENV_PATH,
    }


# ============================================================
# 外勤行程核验配置
# ============================================================
VERIFY_CONFIG = {
    "mileage_threshold_pct": float(os.getenv("MILEAGE_THRESHOLD_PCT", "15")),
    "mileage_warn_pct": float(os.getenv("MILEAGE_WARN_PCT", "5")),
    "time_conflict_minutes": int(os.getenv("TIME_CONFLICT_MINUTES", "30")),
    "regular_location_threshold": int(os.getenv("REGULAR_LOCATION_THRESHOLD", "3")),
    "mcp_timeout_seconds": int(os.getenv("MCP_TIMEOUT_SECONDS", "10")),
    "output_dir": os.path.join(BASE_DIR, "storage", "outputs"),
}

os.makedirs(VERIFY_CONFIG["output_dir"], exist_ok=True)
