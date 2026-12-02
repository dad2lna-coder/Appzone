"""
MailOps configuration management.
Resolves all paths relative to the project root so portable Python installations
work cleanly without system-wide environment dependencies.
Never stores passwords, client secrets, or access tokens.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = PROJECT_ROOT / "data"
EXPORTS_DIR = DATA_DIR / "exports"
LOGS_DIR = DATA_DIR / "logs"
DEFAULT_CONFIG_PATH = DATA_DIR / "config.json"

DEFAULT_CONFIG: dict[str, Any] = {
    "app_name": "MailOps",
    "version": "0.2.0",
    "server": {
        "host": "127.0.0.1",
        "port": 8080,
    },
    "mode": {
        "operating_mode": "live",
        "read_only_enforced": False,
    },
    "database": {
        "path": "data/mailops.db",
    },
    "mailbox": {
        "source_mailbox_upn": "",
        "destination_shared_mailbox_upn": "",
    },
    "processing": {
        "graph_page_size": 100,
        "migration_batch_size": 50,
        "max_retries": 5,
    },
    "logging": {
        "level": "INFO",
        "file": "data/logs/mailops.log",
    },
}


def ensure_directories() -> None:
    """Create required local runtime directories if missing."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    EXPORTS_DIR.mkdir(parents=True, exist_ok=True)
    LOGS_DIR.mkdir(parents=True, exist_ok=True)


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    merged = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def load_config(config_path: Path = DEFAULT_CONFIG_PATH) -> dict[str, Any]:
    """Load configuration from disk, creating defaults if not present."""
    ensure_directories()
    if not config_path.exists():
        config_path.write_text(json.dumps(DEFAULT_CONFIG, indent=2), encoding="utf-8")
        return dict(DEFAULT_CONFIG)

    raw = json.loads(config_path.read_text(encoding="utf-8"))
    return _deep_merge(DEFAULT_CONFIG, raw)


def resolve_project_path(relative_or_abs: str) -> Path:
    """Resolve a path relative to PROJECT_ROOT unless already absolute."""
    candidate = Path(relative_or_abs)
    return candidate if candidate.is_absolute() else (PROJECT_ROOT / candidate).resolve()


def configure_logging(config: dict[str, Any]) -> logging.Logger:
    """Configure file + console logging for MailOps."""
    ensure_directories()
    log_cfg = config.get("logging", {})
    level_name = str(log_cfg.get("level", "INFO")).upper()
    level = getattr(logging, level_name, logging.INFO)
    log_file = resolve_project_path(log_cfg.get("file", "data/logs/mailops.log"))
    log_file.parent.mkdir(parents=True, exist_ok=True)

    logger = logging.getLogger("mailops")
    logger.setLevel(level)
    if not logger.handlers:
        formatter = logging.Formatter(
            "%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )
        file_handler = logging.FileHandler(log_file, encoding="utf-8")
        file_handler.setFormatter(formatter)
        console_handler = logging.StreamHandler()
        console_handler.setFormatter(formatter)
        logger.addHandler(file_handler)
        logger.addHandler(console_handler)
    return logger
