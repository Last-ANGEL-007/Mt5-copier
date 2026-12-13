"""
logging_config.py — MYBOT Professional Logging
"""
import logging
import os
from logging.handlers import RotatingFileHandler
from pathlib import Path

def setup_logger(name: str, log_file: str) -> logging.Logger:
    logger = logging.getLogger(name)
    logger.setLevel(logging.INFO)

    if logger.handlers: return logger   # already configured

    formatter = logging.Formatter(
        "[%(asctime)s] [%(levelname)s] %(name)s -> %(message)s"
    )

    Path(log_file).parent.mkdir(parents=True, exist_ok=True)

    fh = RotatingFileHandler(
        log_file, maxBytes=10_000_000,
        backupCount=5, encoding="utf-8")
    fh.setFormatter(formatter)

    sh = logging.StreamHandler()
    sh.setFormatter(formatter)

    logger.addHandler(fh)
    logger.addHandler(sh)
    return logger

logger = setup_logger("BOT", "logs/bot.log")
