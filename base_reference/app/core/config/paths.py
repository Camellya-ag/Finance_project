"""Filesystem paths relative to the backend repository root."""

from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[3]
DATA_DIR = PROJECT_ROOT / "data"
UPLOAD_ROOT = DATA_DIR / "uploads"
KEY_DIR = PROJECT_ROOT / "key"
LOGS_DIR = PROJECT_ROOT / "logs"
