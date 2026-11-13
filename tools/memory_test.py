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

# core.keep_alive
import socket, urllib.request
from core.keep_alive import keep_alive
s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
srv = keep_alive(port)
ok(srv is not None, "keep_alive: binds a free port")
body = urllib.request.urlopen(f"http://127.0.0.1:{port}/").read().decode()
ok(body == "Cricket Bot is alive and running!", "keep_alive: GET / body unchanged")
ok(urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz").status == 200, "keep_alive: any path is 200")
req = urllib.request.Request(f"http://127.0.0.1:{port}/", method="HEAD")
ok(urllib.request.urlopen(req).status == 200, "keep_alive: HEAD is 200")
ok(keep_alive(port) is None, "keep_alive: port in use returns None, no raise")
srv.shutdown()
_src = open("core/keep_alive.py").read().lower()
ok("import flask" not in _src and "from flask" not in _src, "keep_alive: no Flask import")

# core.fonts
import io, threading
from PIL import ImageFont
from core.fonts import install_font_cache, font_cache_entries
install_font_cache(); install_font_cache()
FP = "assets/fonts/" + sorted(f for f in os.listdir("assets/fonts") if f.endswith(".ttf"))[0]
a = ImageFont.truetype(FP, 24); b = ImageFont.truetype(font=FP, size=24)
ok(a is b, "fonts: positional and keyword calls share one cached font")
ok(ImageFont.truetype(FP, 30) is not a, "fonts: different size, different font")
other = []
t = threading.Thread(target=lambda: other.append(ImageFont.truetype(FP, 24))); t.start(); t.join()
ok(other[0] is not a, "fonts: cache is per thread")
raw = open(FP, "rb").read()
f1 = ImageFont.truetype(io.BytesIO(raw), 24); f2 = ImageFont.truetype(io.BytesIO(raw), 24)
ok(f1 is not f2, "fonts: file objects bypass the cache")
ok(font_cache_entries() >= 3, "fonts: entries counted across threads")

print(f"\nALL {PASS} CHECKS PASSED")
