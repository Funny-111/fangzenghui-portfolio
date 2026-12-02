import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RUNTIME = Path(os.environ.get('SAAS_RUNTIME', ROOT / '.saas-runtime')).resolve()
MAX_ROWS = 200
MAX_BYTES = 256_000
SQL_SECONDS = 5


def runtime_dir():
    RUNTIME.mkdir(parents=True, exist_ok=True)
    return RUNTIME
