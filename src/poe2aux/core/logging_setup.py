"""统一日志：控制台 + 滚动文件，并对 POESESSID 等敏感串做脱敏。"""

from __future__ import annotations

import logging
import re
import sys
from logging.handlers import RotatingFileHandler

from .paths import log_dir

_CONFIGURED = False

_SENSITIVE_PATTERNS = [
    re.compile(r"(POESESSID=)([^;\s\"']+)", re.IGNORECASE),
    re.compile(r"(\"poesessid\"\s*:\s*\")([^\"]+)", re.IGNORECASE),
    re.compile(r"(discord(?:app)?\.com/api/webhooks/)(\S+)", re.IGNORECASE),
]


class RedactFilter(logging.Filter):
    """把日志里的会话票据替换成掩码，避免用户贴日志时泄露账号。"""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            msg = record.getMessage()
        except Exception:  # pragma: no cover - 防御性
            return True
        redacted = msg
        for pattern in _SENSITIVE_PATTERNS:
            redacted = pattern.sub(lambda m: f"{m.group(1)}***REDACTED***", redacted)
        if redacted != msg:
            record.msg = redacted
            record.args = ()
        return True


def setup_logging(level: int | str = logging.INFO) -> None:
    global _CONFIGURED
    if _CONFIGURED:
        return
    _CONFIGURED = True

    if isinstance(level, str):
        level = getattr(logging, level.upper(), logging.INFO)

    root = logging.getLogger()
    root.setLevel(level)
    fmt = logging.Formatter(
        "%(asctime)s %(levelname)-7s [%(name)s] %(message)s",
        datefmt="%H:%M:%S",
    )
    redactor = RedactFilter()

    stream = sys.stderr if sys.stderr is not None else sys.stdout
    if stream is not None:
        console = logging.StreamHandler(stream)
        console.setFormatter(fmt)
        console.addFilter(redactor)
        root.addHandler(console)

    try:
        fileh = RotatingFileHandler(
            log_dir() / "poe2aux.log",
            maxBytes=2 * 1024 * 1024,
            backupCount=3,
            encoding="utf-8",
        )
        fileh.setFormatter(fmt)
        fileh.addFilter(redactor)
        root.addHandler(fileh)
    except OSError:
        pass

    # 第三方库降噪
    for noisy in ("httpx", "httpcore", "websockets", "uvicorn.access", "PIL"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def get_logger(name: str) -> logging.Logger:
    setup_logging()
    return logging.getLogger(name)
