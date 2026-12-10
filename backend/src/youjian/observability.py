"""Application-owned diagnostic events, isolated per running data directory."""

import asyncio
import logging
import os
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from logging.handlers import RotatingFileHandler
from pathlib import Path
from shlex import quote
from time import gmtime, monotonic

from youjian.models import ApiError

Scalar = str | int | float | bool | None
_sink = ContextVar("youjian_logger", default=logging.getLogger("youjian.events"))
_fields: ContextVar[dict[str, Scalar]] = ContextVar("youjian_log_fields", default={})


class _UTCFormatter(logging.Formatter):
    converter = staticmethod(gmtime)
    default_msec_format = "%s.%03dZ"


def _configured_level() -> int:
    name = os.environ.get("YOUJIAN_LOG_LEVEL", "INFO").strip().upper()
    if name not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
        raise ValueError("YOUJIAN_LOG_LEVEL 须为 DEBUG、INFO、WARNING、ERROR 或 CRITICAL。")
    return logging.getLevelNamesMapping()[name]


def current_logger() -> logging.Logger:
    return _sink.get()


@contextmanager
def use_logger(logger: logging.Logger) -> Iterator[None]:
    token = _sink.set(logger)
    try:
        yield
    finally:
        _sink.reset(token)


@contextmanager
def runtime_logging(data_dir: Path) -> Iterator[None]:
    """Own the handlers for one running instance, including shutdown and rotation."""
    logger = logging.Logger("youjian.events", level=_configured_level())
    directory = data_dir / "logs"
    directory.mkdir(mode=0o700, exist_ok=True)
    log_file = RotatingFileHandler(
        directory / "system.log", maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8"
    )
    console = logging.StreamHandler()
    formatter = _UTCFormatter("%(asctime)s %(levelname)-8s %(name)s - %(message)s")
    for handler in (log_file, console):
        handler.setFormatter(formatter)
        logger.addHandler(handler)
    try:
        with use_logger(logger):
            yield
    finally:
        for handler in (log_file, console):
            logger.removeHandler(handler)
            handler.close()


@contextmanager
def log_context(**fields: Scalar) -> Iterator[None]:
    token = _fields.set({**_fields.get(), **fields})
    try:
        yield
    finally:
        _fields.reset(token)


def event(name: str, *, level: int = logging.INFO, **fields: Scalar) -> None:
    """Pass only application-defined labels, generated identifiers, counts and timings."""
    logger = current_logger()
    if logger.isEnabledFor(level):
        context = {key: value for key, value in _fields.get().items() if key not in fields}
        details = " ".join(
            f"{key}={_format_value(value)}"
            for key, value in (fields | context).items()
            if value is not None
        )
        logger.log(level, "%s%s", name, f" {details}" if details else "")


def _format_value(value: str | int | float | bool) -> str:
    """Keep a diagnostic field on one line, including when it contains whitespace."""
    return quote(str(value).replace("\r", r"\r").replace("\n", r"\n"))


@contextmanager
def operation(name: str, **fields: Scalar) -> Iterator[dict[str, Scalar]]:
    """Time a stage and record its outcome without logging exception text."""
    start = monotonic()
    with log_context(**fields):
        event(name + ".started")
        result: dict[str, Scalar] = {}
        try:
            yield result
        except asyncio.CancelledError:
            event(name + ".cancelled", duration_ms=round((monotonic() - start) * 1000))
            raise
        except Exception as exc:
            details = {"error_code": exc.detail.code} if isinstance(exc, ApiError) else {}
            event(
                name + ".failed",
                level=logging.WARNING,
                duration_ms=round((monotonic() - start) * 1000),
                error_type=type(exc).__name__,
                **details,
            )
            raise
        else:
            event(name + ".completed", duration_ms=round((monotonic() - start) * 1000), **result)
