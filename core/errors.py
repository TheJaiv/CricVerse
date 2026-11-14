"""Logging setup and optional error reporting (Sentry).

`setup_logging()` sends every log record, the bot's and discord.py's, to stdout as
one line each: level, logger name, message. Render's log view adds the timestamp
and makes these lines searchable (filter on "ERROR" or a logger name).

`init_error_reporting()` turns on Sentry only when the SENTRY_DSN environment
variable is set. Without it `sentry_sdk` is never imported, so it costs no memory.
`report(exc)` sends one exception to Sentry when it is on and is a no-op otherwise.
Records logged at ERROR (discord.py's "Ignoring exception in ..." lines, for one)
reach Sentry through its logging integration as well, except from the loggers in
REPORTED_EXPLICITLY: their errors are sent with `report()`, which adds context, so
the log line must not create a second event.
"""
from __future__ import annotations

import logging
import os
import sys

_HANDLER_MARK = "_cricverse_handler"
REPORTED_EXPLICITLY = ("cricverse.commands", "cricverse.backup")
_sentry = None  # the sentry_sdk module once initialised


def setup_logging(level: str | int | None = None) -> logging.Logger:
    """Install the stdout handler on the root logger (once). Level from
    CRICVERSE_LOG_LEVEL, default INFO. Returns the "cricverse" logger."""
    root = logging.getLogger()
    if not any(getattr(h, _HANDLER_MARK, False) for h in root.handlers):
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(logging.Formatter("%(levelname)-7s %(name)s: %(message)s"))
        setattr(handler, _HANDLER_MARK, True)
        root.addHandler(handler)
    if level is None:
        level = os.environ.get("CRICVERSE_LOG_LEVEL", "INFO").strip().upper() or "INFO"
    try:
        root.setLevel(level)
    except (ValueError, TypeError):
        root.setLevel(logging.INFO)
    # discord.py's gateway chatter at DEBUG is huge; INFO is what is useful on a host.
    logging.getLogger("discord").setLevel(max(root.level, logging.INFO))
    return logging.getLogger("cricverse")


def init_error_reporting() -> bool:
    """Start Sentry when SENTRY_DSN is set. Returns True when it is on."""
    global _sentry
    dsn = os.environ.get("SENTRY_DSN", "").strip()
    if not dsn:
        return False
    if _sentry is not None:
        return True
    try:
        import sentry_sdk
    except ImportError:
        logging.getLogger("cricverse").warning(
            "SENTRY_DSN is set but sentry-sdk is not installed; error reporting is off")
        return False
    sentry_sdk.init(
        dsn=dsn,
        environment=os.environ.get("SENTRY_ENVIRONMENT", "production"),
        release=os.environ.get("RENDER_GIT_COMMIT") or None,
        send_default_pii=False,
        traces_sample_rate=0.0,
        max_breadcrumbs=30,
    )
    try:
        from sentry_sdk.integrations.logging import ignore_logger
        for name in REPORTED_EXPLICITLY:
            ignore_logger(name)
    except ImportError:
        pass
    _sentry = sentry_sdk
    logging.getLogger("cricverse").info("error reporting on (Sentry)")
    return True


def report(exc: BaseException, **context) -> None:
    """Send one exception to Sentry with some context. Never raises."""
    if _sentry is None:
        return
    try:
        with _sentry.new_scope() as scope:
            for key, value in context.items():
                scope.set_extra(key, value)
            _sentry.capture_exception(exc)
    except Exception:
        logging.getLogger("cricverse").debug("Sentry capture failed", exc_info=True)


def enabled() -> bool:
    return _sentry is not None
