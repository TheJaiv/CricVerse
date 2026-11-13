"""Self-test for tools/run_tests.py, the runner CI uses for every tools/*_test.py suite.

Each test builds fake suites in a temporary directory and checks how the runner
treats them: passing, failing, hanging, unable to import, and production
environment variables that must never reach a suite.
"""
import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import tools.run_tests as RT

PASS = 0


def ok(cond, label):
    global PASS
    assert cond, f"FAIL: {label}"
    PASS += 1
    print(label)


def fake(d, name, body):
    (d / f"{name}_test.py").write_text(body + "\n")


def test_discovers_all_suites_sorted(d):
    fake(d, "b", "pass"); fake(d, "a", "pass"); (d / "helper.py").write_text("")
    ok([p.name for p in RT.discover(d)] == ["a_test.py", "b_test.py"], "discover: only *_test.py, sorted")


def test_pass_and_fail(d):
    fake(d, "good", "print('ALL 3 CHECKS PASSED')"); fake(d, "bad", "assert False, 'FAIL: boom'")
    good, bad = RT.run_suite(d / "good_test.py", 30), RT.run_suite(d / "bad_test.py", 30)
    ok(good.passed and good.name == "good" and "ALL 3 CHECKS PASSED" in good.output, "passing suite")
    ok(not bad.passed and "FAIL: boom" in bad.output, "failing assert fails the suite")
    ok(RT.main(["--dir", str(d)]) == 1, "main returns 1 when any suite fails")
    ok(RT.main(["--dir", str(d), "good"]) == 0, "main runs only the named suite")
    ok(RT.main(["--dir", str(d), "nope"]) == 2, "unknown suite name is an error")


def test_hang_is_killed(d):
    fake(d, "hang", "import time; print('started', flush=True); time.sleep(60)")
    t0 = time.monotonic(); r = RT.run_suite(d / "hang_test.py", 2)
    ok(r.returncode == 124 and "started" in r.output and "TIMED OUT after 2s" in r.output, "hang killed, output kept")
    ok(time.monotonic() - t0 < 10, "timeout returns promptly")


def test_no_suites_is_an_error(d):
    ok(RT.main(["--dir", str(d)]) == 2, "empty directory exits 2")


def test_import_error_fails_with_traceback(d):
    fake(d, "imp", "import module_that_does_not_exist")
    r = RT.run_suite(d / "imp_test.py", 30)
    ok(not r.passed and "ModuleNotFoundError" in r.output, "import error fails with traceback")


def test_env_is_sandboxed(d):
    fake(d, "env", "import os\nassert os.environ['MONGO_URI'] == ''\nassert os.environ['DISCORD_TOKEN'] == ''\n"
                   "assert os.environ['CRICVERSE_STATS_LOCAL_ONLY'] == '1'")
    saved = {k: os.environ.get(k) for k in ("MONGO_URI", "DISCORD_TOKEN")}
    os.environ["MONGO_URI"] = "mongodb+srv://real"; os.environ["DISCORD_TOKEN"] = "real"
    try:
        ok(RT.run_suite(d / "env_test.py", 30).passed, "production env vars blanked for suites")
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def _with_env(values, fn):
    saved = {k: os.environ.get(k) for k in values}
    os.environ.update(values)
    try:
        return fn()
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


def test_other_secrets_are_removed(d):
    fake(d, "sec", "import os\nassert 'MONGO_PASSWORD' not in os.environ\n"
                   "assert 'DISCORD_CLIENT_SECRET' not in os.environ\nassert os.environ['MONGO_URI'] == ''")
    r = _with_env({"MONGO_PASSWORD": "real", "DISCORD_CLIENT_SECRET": "real"},
                  lambda: RT.run_suite(d / "sec_test.py", 30))
    ok(r.passed, "every other MONGO_* and DISCORD_* variable is removed")


def test_asserts_cannot_be_switched_off(d):
    fake(d, "opt", "assert False, 'a failing check'")
    r = _with_env({"PYTHONOPTIMIZE": "1"}, lambda: RT.run_suite(d / "opt_test.py", 30))
    ok(not r.passed, "PYTHONOPTIMIZE in the parent does not turn a failing assert into a pass")


def test_runs_from_repo_root(d):
    fake(d, "cwd", f"import os\nassert os.getcwd() == {str(RT.REPO_ROOT)!r}")
    ok(RT.run_suite(d / "cwd_test.py", 30).passed, "suite runs from repo root")


def main():
    for test in (test_discovers_all_suites_sorted, test_pass_and_fail, test_hang_is_killed,
                 test_no_suites_is_an_error, test_import_error_fails_with_traceback,
                 test_env_is_sandboxed, test_other_secrets_are_removed,
                 test_asserts_cannot_be_switched_off, test_runs_from_repo_root):
        with tempfile.TemporaryDirectory() as tmp:
            test(Path(tmp))
    print(f"\nALL {PASS} CHECKS PASSED")


if __name__ == "__main__":
    main()
