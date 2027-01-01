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
rep = M.format_report([("RSS", "120.0 MB"), ("Active matches", 42)])
ok(rep.startswith("```") and rep.endswith("```"), "format_report: code block")
ok("RSS:            120.0 MB" in rep and "Active matches: 42" in rep, "format_report: aligned labels")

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
_go, _done = threading.Event(), threading.Event()
def _hold():
    ImageFont.truetype(FP, 33); _go.set(); _done.wait()
_th = threading.Thread(target=_hold); _th.start(); _go.wait()
ok(font_cache_entries() >= 3, "fonts: entries counted across live threads")
_done.set(); _th.join()

# review fixes: stalled client, dead-thread font caches, byte-bounded LRU
import gc as _gc
s2 = socket.socket(); s2.bind(("127.0.0.1", 0)); port2 = s2.getsockname()[1]; s2.close()
srv2 = keep_alive(port2)
stall = socket.create_connection(("127.0.0.1", port2))      # opens, never sends
ok(urllib.request.urlopen(f"http://127.0.0.1:{port2}/", timeout=3).status == 200,
   "keep_alive: a stalled client does not block other requests")
stall.close(); srv2.shutdown()

before = font_cache_entries()
t = threading.Thread(target=lambda: ImageFont.truetype(FP, 41)); t.start(); t.join(); del t
_gc.collect()
ok(font_cache_entries() <= before, "fonts: a finished thread's cache is freed")
for sz in range(50, 70):
    ImageFont.truetype(FP, sz)
from core import fonts as _F
ok(len(_F._local.fonts) <= 8, "fonts: per-thread cache holds at most 8 fonts")

L = M.ByteLRU(100, len)
L.put("a", b"x" * 40); L.put("b", b"y" * 40)
ok(L.get("a") == b"x" * 40 and L.nbytes == 80, "ByteLRU: stores and counts bytes")
L.put("c", b"z" * 40)                    # over budget: evicts least recently used ("b")
ok(L.get("b") is None and L.get("a") is not None and L.nbytes == 80, "ByteLRU: evicts LRU by bytes")
L.put("big", b"q" * 500)
ok(L.get("big") is None and L.nbytes == 80, "ByteLRU: oversized value not stored")
L.put("a", b"x" * 10)
ok(L.nbytes == 50 and len(L) == 2, "ByteLRU: replacing a key updates the byte count")

print(f"\nALL {PASS} CHECKS PASSED")
