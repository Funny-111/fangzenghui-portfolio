import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    database_url: str = "sqlite:///./saas-data/app.db"
    data_dir: Path = Path("saas-data")
    mode: str = "demo"
    secure_cookie: bool = False
    origins: tuple[str, ...] = ("http://localhost:5173", "http://127.0.0.1:5173", "http://testserver")
    lease_seconds: int = 180
    task_seconds: int = 600

    @classmethod
    def env(cls):
        return cls(
            database_url=os.getenv("SAAS_DATABASE_URL", cls.database_url),
            data_dir=Path(os.getenv("SAAS_DATA_DIR", "saas-data")),
            mode=os.getenv("SAAS_MODE", "demo"),
            secure_cookie=os.getenv("SAAS_SECURE_COOKIE", "0") == "1",
            origins=tuple(os.getenv("SAAS_ORIGINS", ",".join(cls.origins)).split(",")),
        )

    def validate(self):
        if self.mode not in {"demo", "live"}:
            raise ValueError("SAAS_MODE must be demo or live")
        if self.mode == "live":
            required = ("SAAS_MODEL_API_KEY", "SAAS_MODEL", "SAAS_MODEL_BASE_URL", "SAAS_TAVILY_API_KEY", "SAAS_CLAMD_HOST")
            if any(not os.getenv(key) for key in required):
                raise ValueError("Live mode requires explicit model, search and scanner configuration")
