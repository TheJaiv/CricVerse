"""Process memory helpers.

The bot renders images with Pillow on a pool of worker threads (asyncio.to_thread).
glibc gives every thread its own malloc arena and rarely hands freed heap back to the
OS, so RSS on the Linux host climbs and never comes down even when Python has freed
everything. Two levers fix most of that:

  * tune_allocator() caps the number of arenas (same effect as MALLOC_ARENA_MAX=2).
    It must run before any thread starts, so bot.py calls it on its first line.
  * trim() asks glibc to release free heap pages (malloc_trim). The bot calls it on a
    timer and from `cv memstats trim`.

Both are Linux-only and silently do nothing elsewhere (the owner develops on macOS).
"""
import os
import sys
import threading
from collections import OrderedDict

_M_ARENA_MAX = -8          # from glibc's <malloc.h>
_libc = None


def _glibc():
    """The glibc handle, or None when not on Linux/glibc."""
    global _libc
    if _libc is None:
        if not sys.platform.startswith("linux"):
            _libc = False
        else:
            try:
                import ctypes
                _libc = ctypes.CDLL("libc.so.6")
            except Exception:
                _libc = False
    return _libc or None


def tune_allocator(arena_max: int = 2) -> bool:
    """Cap glibc malloc arenas. True if applied; False off Linux or on any failure."""
    libc = _glibc()
    if libc is None:
        return False
    try:
        return bool(libc.mallopt(_M_ARENA_MAX, int(arena_max)))
    except Exception:
        return False


def trim() -> bool:
    """Return free heap pages to the OS. True if malloc_trim was called."""
    libc = _glibc()
    if libc is None:
        return False
    try:
        libc.malloc_trim(0)
        return True
    except Exception:
        return False


def rss_mb():
    """Current resident memory in MB, or None where /proc is missing (not Linux)."""
    try:
        with open("/proc/self/statm") as f:
            resident_pages = int(f.read().split()[1])
        return resident_pages * os.sysconf("SC_PAGE_SIZE") / (1024 * 1024)
    except Exception:
        return None


def peak_rss_mb():
    """Peak resident memory since start in MB, or None where `resource` is missing."""
    try:
        import resource
        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    except Exception:
        return None
    # ru_maxrss is bytes on macOS, kilobytes on Linux.
    return peak / (1024 * 1024) if sys.platform == "darwin" else peak / 1024


def format_report(rows) -> str:
    """Render (label, value) rows as an aligned `label: value` block for Discord."""
    width = max((len(str(label)) for label, _ in rows), default=0) + 1
    lines = [f"{(str(label) + ':').ljust(width)} {value}" for label, value in rows]
    return "```\n" + "\n".join(lines) + "\n```"


class ByteLRU:
    """Thread-safe LRU cache bounded by total size in bytes, not entry count.

    `sizeof(value)` gives each value's size. Values bigger than the whole budget are
    not stored. Used for decoded emoji images, whose size varies with the request.
    """

    def __init__(self, max_bytes: int, sizeof):
        self.max_bytes = int(max_bytes)
        self._sizeof = sizeof
        self._data = OrderedDict()          # key -> (value, size)
        self._bytes = 0
        self._lock = threading.Lock()

    def get(self, key):
        with self._lock:
            hit = self._data.get(key)
            if hit is None:
                return None
            self._data.move_to_end(key)
            return hit[0]

    def put(self, key, value) -> None:
        size = int(self._sizeof(value))
        with self._lock:
            old = self._data.pop(key, None)
            if old is not None:
                self._bytes -= old[1]
            if size > self.max_bytes:
                return
            self._data[key] = (value, size)
            self._bytes += size
            while self._bytes > self.max_bytes:
                _, (_, s) = self._data.popitem(last=False)
                self._bytes -= s

    def __len__(self):
        return len(self._data)

    @property
    def nbytes(self) -> int:
        return self._bytes
