from __future__ import annotations

import json
import logging
import os
from datetime import datetime, timezone
from logging.handlers import TimedRotatingFileHandler
from typing import Any, Dict


class JSONFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: Dict[str, Any] = {
            "timestamp": datetime.now(timezone.utc).isoformat() + "Z",
            "level": record.levelname,
            "logger_name": record.name,
            "message": record.getMessage(),
        }

        # Include extra fields if present
        for key, value in record.__dict__.items():
            if key in {"name", "msg", "args", "levelname", "levelno", "pathname", "filename", "module", "exc_info", "exc_text", "stack_info", "lineno", "funcName", "created", "msecs", "relativeCreated", "thread", "threadName", "processName", "process", "message"}:
                continue
            try:
                json.dumps(value)
                payload[key] = value
            except Exception:
                payload[key] = str(value)

        # Exception details if present
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)

        return json.dumps(payload, ensure_ascii=False)


def setup_logging(level: str = None) -> None:
    # Import here to avoid circular dependency
    from .config_loader import get_config
    
    # Priority: passed parameter > env variable > default
    log_level = (level or os.getenv("LOG_LEVEL", "INFO")).upper()
    
    # Read log directory from config first, then allow override via env, finally default
    log_dir = get_config("storage.log_directory", None)
    if not log_dir:
        log_dir = os.getenv("ARB_STORAGE_LOG_DIRECTORY", None)
    if not log_dir:
        log_dir = os.path.join(os.getcwd(), "logs")
    
    # Ensure the directory exists
    os.makedirs(log_dir, exist_ok=True)

    # Use daily rotating log file with date suffix
    log_file = os.path.join(log_dir, "arbitrage.json")

    root_logger = logging.getLogger()
    root_logger.setLevel(getattr(logging, log_level, logging.INFO))

    # File handler with daily rotation at UTC midnight, keeping 30 days of logs
    file_handler = TimedRotatingFileHandler(
        log_file,
        when="midnight",
        interval=1,
        backupCount=30,
        encoding="utf-8",
        utc=True  # Rotate at UTC midnight
    )
    file_handler.setFormatter(JSONFormatter())

    # Console handler with simple format
    console_handler = logging.StreamHandler()
    console_handler.setFormatter(logging.Formatter("[%(levelname)s] %(name)s: %(message)s"))

    # Avoid duplicate handlers on repeated setup
    for h in list(root_logger.handlers):
        root_logger.removeHandler(h)

    root_logger.addHandler(file_handler)
    root_logger.addHandler(console_handler)


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(name)


