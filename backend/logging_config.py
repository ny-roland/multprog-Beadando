"""Közös naplózási beállítás a backendhez és a karbantartó programhoz."""
from __future__ import annotations

import logging
import re

_SECRET_PATTERNS = [
    # jelszó kapcsolati címben: scheme://user:JELSZO@host
    (re.compile(r"(://[^:/@\s]+:)[^@\s]+(@)"), r"\1***\2"),
    # Bearer tokenek
    (re.compile(r"(Bearer\s+)[A-Za-z0-9._\-]+"), r"\1***"),
]


def redact(text: str) -> str:
    """Kitakarja a jelszavakat és tokeneket egy szövegben (naplózás előtt)."""
    for pattern, repl in _SECRET_PATTERNS:
        text = pattern.sub(repl, text)
    return text


class RedactingFilter(logging.Filter):
    """Naplószűrő, amely minden üzenetből kitakarja a titkokat."""

    def filter(self, record: logging.LogRecord) -> bool:  # noqa: D401
        record.msg = redact(record.getMessage())
        record.args = ()
        return True


def setup_logging(level: str = "INFO", log_file: str | None = None) -> None:
    """Beállítja a gyökérnaplózót: komponensnév, szint, időbélyeg, titokszűrés."""
    handlers: list[logging.Handler] = [logging.StreamHandler()]
    if log_file:
        handlers.append(logging.FileHandler(log_file, encoding="utf-8"))
    fmt = logging.Formatter("%(asctime)s %(levelname)-8s [%(name)s] %(message)s")
    root = logging.getLogger()
    root.handlers.clear()
    for handler in handlers:
        handler.setFormatter(fmt)
        handler.addFilter(RedactingFilter())
        root.addHandler(handler)
    root.setLevel(level.upper())
    logging.getLogger("httpx").setLevel(logging.WARNING)
