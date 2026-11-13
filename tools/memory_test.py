# Memory helpers headless tests - allocator tuning, RSS readout, keep-alive server,
# per-thread font cache. Run from repo root: python tools/memory_test.py
import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.chdir(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
PASS = 0
def ok(c, label):
    global PASS
    assert c, "FAIL: " + label
    PASS += 1
    print("" + label)


# core.memory
from core import memory as M
import platform
linux = platform.system() == "Linux"
ok(M.tune_allocator() is linux, "tune_allocator: True only on Linux, never raises")
ok(M.trim() is linux, "trim: True only on Linux, never raises")
r = M.rss_mb()
ok(r is None if not linux else r > 1, "rss_mb: current RSS on Linux, None elsewhere")
p = M.peak_rss_mb()
ok(p is not None and 5 < p < 100_000, "peak_rss_mb: sane MB value on mac/Linux")
rep = M.format_report([("RSS", "120.0 MB"), ("Careers cached", 42)])
ok(rep.startswith("```") and rep.endswith("```"), "format_report: code block")
ok("RSS:            120.0 MB" in rep and "Careers cached: 42" in rep, "format_report: aligned labels")

print(f"\nALL {PASS} CHECKS PASSED")
