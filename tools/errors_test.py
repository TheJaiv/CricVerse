"""Tests for core/errors.py: logging setup and the optional Sentry hook.

    python3 tools/errors_test.py
"""
import importlib
import io
import logging
import os
import sys
import types
from contextlib import contextmanager

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

PASS = FAIL = 0


def ok(cond, label):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  ok   {label}")
    else:
        FAIL += 1
        print(f"  FAIL {label}")


def fresh():
    sys.modules.pop("core.errors", None)
    return importlib.import_module("core.errors")


class FakeScope:
    def __init__(self, log):
        self.log = log

    def set_extra(self, key, value):
        self.log.append(("extra", key, value))

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def fake_sentry(log):
    mod = types.ModuleType("sentry_sdk")
    mod.init = lambda **kw: log.append(("init", kw))
    mod.capture_exception = lambda exc: log.append(("capture", type(exc).__name__))
    mod.new_scope = lambda: FakeScope(log)
    integrations = types.ModuleType("sentry_sdk.integrations")
    logging_mod = types.ModuleType("sentry_sdk.integrations.logging")
    logging_mod.ignore_logger = lambda name: log.append(("ignore", name))
    integrations.logging = logging_mod
    mod.integrations = integrations
    sys.modules["sentry_sdk.integrations"] = integrations
    sys.modules["sentry_sdk.integrations.logging"] = logging_mod
    return mod


def drop_sentry():
    for name in ("sentry_sdk", "sentry_sdk.integrations", "sentry_sdk.integrations.logging"):
        sys.modules.pop(name, None)


@contextmanager
def env(**values):
    old = {k: os.environ.get(k) for k in values}
    for k, v in values.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v
    try:
        yield
    finally:
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def main():
    root = logging.getLogger()
    saved_handlers, saved_level = list(root.handlers), root.level

    print("logging")
    E = fresh()
    buf = io.StringIO()
    real_stdout = sys.stdout
    sys.stdout = buf
    try:
        log = E.setup_logging()
        E.setup_logging()  # second call must not add a second handler
        log.info("hello %s", "world")
        logging.getLogger("discord.gateway").debug("noise")
    finally:
        sys.stdout = real_stdout
    marked = [h for h in root.handlers if getattr(h, "_cricverse_handler", False)]
    ok(len(marked) == 1, "one handler however often setup_logging runs")
    ok("INFO    cricverse: hello world" in buf.getvalue(), f"lines carry level and logger ({buf.getvalue()!r})")
    ok("noise" not in buf.getvalue(), "discord DEBUG chatter is dropped")
    with env(CRICVERSE_LOG_LEVEL="bogus"):
        E.setup_logging()
    ok(root.level == logging.INFO, "an unknown level falls back to INFO")
    with env(CRICVERSE_LOG_LEVEL="warning"):
        E.setup_logging()
    ok(root.level == logging.WARNING, "CRICVERSE_LOG_LEVEL is honoured")

    print("error reporting")
    sys.modules.pop("sentry_sdk", None)
    E = fresh()
    with env(SENTRY_DSN=None):
        ok(E.init_error_reporting() is False, "off without SENTRY_DSN")
    ok("sentry_sdk" not in sys.modules, "sentry_sdk is not imported when off")
    E.report(RuntimeError("x"))
    ok(True, "report() without Sentry is a no-op")

    calls = []
    sys.modules["sentry_sdk"] = fake_sentry(calls)
    try:
        E = fresh()
        with env(SENTRY_DSN="https://key@example.invalid/1", RENDER_GIT_COMMIT="abc123"):
            ok(E.init_error_reporting() is True, "on with SENTRY_DSN")
            ok(E.init_error_reporting() is True and sum(c[0] == "init" for c in calls) == 1,
               "initialised once")
        init = next(c[1] for c in calls if c[0] == "init")
        ok(init["send_default_pii"] is False and init["traces_sample_rate"] == 0.0,
           "no PII and no tracing")
        ok(init["release"] == "abc123", "release is the deployed commit")
        ok(("ignore", "cricverse.commands") in calls and ("ignore", "cricverse.backup") in calls,
           "explicitly reported loggers do not create a second event")
        E.report(ValueError("boom"), command="profile")
        ok(("capture", "ValueError") in calls and ("extra", "command", "profile") in calls,
           f"report() captures with context ({calls})")

        def broken(exc):
            raise RuntimeError("network down")
        sys.modules["sentry_sdk"].capture_exception = broken
        E.report(ValueError("again"))
        ok(True, "report() never raises")
    finally:
        drop_sentry()

    sys.modules["sentry_sdk"] = None  # import fails
    try:
        E = fresh()
        with env(SENTRY_DSN="https://key@example.invalid/1"):
            ok(E.init_error_reporting() is False, "a missing sentry-sdk only logs a warning")
    finally:
        sys.modules.pop("sentry_sdk", None)

    root.handlers[:] = saved_handlers
    root.setLevel(saved_level)
    if FAIL:
        print(f"\n{FAIL} CHECK(S) FAILED, {PASS} passed")
        sys.exit(1)
    print(f"\nALL {PASS} CHECKS PASSED")


if __name__ == "__main__":
    main()
