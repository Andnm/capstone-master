# Puts the backend package and its .env on sys.path for the dataset builder
from __future__ import annotations

import sys
from pathlib import Path

ML_DIR = Path(__file__).resolve().parents[2]
SHARED_DIR = ML_DIR / "shared"
PROJECT_DIR = ML_DIR.parent
REPO_ROOT = PROJECT_DIR.parent
BACKEND_DIR = PROJECT_DIR / "backend"
DATASET_OUTPUT_ROOT = REPO_ROOT / "outputs" / "datasets"
HOLIDAYS_CSV = PROJECT_DIR / "data" / "vn_holidays.csv"

_ready = False


def ensure_backend_importable() -> None:
    global _ready
    if _ready:
        return
    if str(BACKEND_DIR) not in sys.path:
        sys.path.insert(0, str(BACKEND_DIR))
    from dotenv import load_dotenv

    load_dotenv(BACKEND_DIR / ".env", override=False)
    _ready = True


ensure_backend_importable()
