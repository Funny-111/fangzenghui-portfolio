"""路径与配置：用 Path(__file__) 推导，不依赖 cwd；.env 里可覆盖"""
from pathlib import Path

from dotenv import load_dotenv

# 项目根目录 = backend/ 的上一级
PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = PROJECT_ROOT / "data"
DB_PATH = DATA_DIR / "app.db"

load_dotenv(PROJECT_ROOT / ".env", override=False)


def get_config(key: str, default: str = "") -> str:
    """从环境变量读取配置"""
    import os
    return os.getenv(key, default)


def get_debug() -> bool:
    """调试模式开关：.env 的 DEBUG=1/true 开启；默认关闭（生产安全默认）

    Werkzeug 调试器可被利用执行代码，绝不能作为默认值。
    """
    return get_config("DEBUG", "").strip().lower() in ("1", "true", "yes", "on")


def ensure_data_dir() -> Path:
    """确保 data/ 存在并返回其路径"""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    return DATA_DIR
