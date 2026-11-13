"""Run every CricVerse test suite (tools/*_test.py), each in its own Python process.

Usage:
    python3 tools/run_tests.py                  # all suites
    python3 tools/run_tests.py career_flow      # only the named suites
    python3 tools/run_tests.py --timeout 300    # per-suite time limit in seconds

Suites always run from the repository root with production services switched off:
CRICVERSE_STATS_LOCAL_ONLY=1, and MONGO_URI and DISCORD_TOKEN set to empty strings,
whatever the calling shell has exported. GitHub Actions runs this same command.

Exit codes: 0 every suite passed, 1 at least one failed or timed out,
2 no suites were found or a named suite does not exist.
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
TIMEOUT_RC = 124
TAIL_LINES = 40

_SANDBOX_ENV = {
    "CRICVERSE_STATS_LOCAL_ONLY": "1",
    "MONGO_URI": "",
    "DISCORD_TOKEN": "",
    "PYTHONUNBUFFERED": "1",
}


@dataclass
class SuiteResult:
    name: str
    returncode: int
    seconds: float
    output: str

    @property
    def passed(self) -> bool:
        return self.returncode == 0


def suite_name(path: Path) -> str:
    return path.stem[: -len("_test")] if path.stem.endswith("_test") else path.stem


def discover(directory: Path) -> list[Path]:
    return sorted(Path(directory).glob("*_test.py"), key=lambda p: p.name)


def _text(data) -> str:
    if data is None:
        return ""
    if isinstance(data, bytes):
        return data.decode("utf-8", errors="replace")
    return data


def _suite_env() -> dict:
    # Drop every other database or Discord secret, and PYTHONOPTIMIZE, which
    # would strip the asserts most suites use to report a failure.
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("MONGO_", "DISCORD_")) and k != "PYTHONOPTIMIZE"}
    return {**env, **_SANDBOX_ENV}


def run_suite(path: Path, timeout: float) -> SuiteResult:
    env = _suite_env()
    start = time.monotonic()
    try:
        proc = subprocess.run(
            [sys.executable, str(path)], cwd=REPO_ROOT, env=env, timeout=timeout,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
            encoding="utf-8", errors="replace",
        )
        rc, output = proc.returncode, proc.stdout or ""
    except subprocess.TimeoutExpired as exc:
        output = _text(exc.output)
        if output and not output.endswith("\n"):
            output += "\n"
        rc, output = TIMEOUT_RC, output + f"TIMED OUT after {timeout:.0f}s\n"
    return SuiteResult(suite_name(path), rc, time.monotonic() - start, output)


def _last_line(output: str) -> str:
    lines = [ln.strip() for ln in output.splitlines() if ln.strip()]
    return lines[-1][:70] if lines else ""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run every tools/*_test.py suite.")
    parser.add_argument("--dir", type=Path, default=REPO_ROOT / "tools",
                        help="directory holding the *_test.py suites")
    parser.add_argument("--timeout", type=float, default=900,
                        help="seconds before a suite is killed and counted as failed")
    parser.add_argument("names", nargs="*", help="run only these suites, e.g. career_flow")
    args = parser.parse_args(argv)

    suites = discover(args.dir)
    if not suites:
        print(f"no test suites found in {args.dir}")
        return 2
    if args.names:
        by_name = {suite_name(p): p for p in suites}
        unknown = [n for n in args.names if n not in by_name]
        for n in unknown:
            print(f"unknown suite: {n}")
        if unknown:
            return 2
        suites = [by_name[n] for n in args.names]

    results = []
    for path in suites:
        r = run_suite(path, args.timeout)
        results.append(r)
        status = "PASS" if r.passed else "FAIL"
        print(f"{status}  {r.name:<18} {r.seconds:6.1f}s  {_last_line(r.output)}", flush=True)

    failed = [r for r in results if not r.passed]
    for r in failed:
        print(f"\n──── {r.name} (last {TAIL_LINES} lines) ────")
        print("\n".join(r.output.splitlines()[-TAIL_LINES:]))
    print(f"\n{len(results) - len(failed)}/{len(results)} suites passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
