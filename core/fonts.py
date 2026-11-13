"""Per-thread cache for PIL.ImageFont.truetype.

Every image render used to reload its TrueType fonts from disk (dozens of
`ImageFont.truetype(path, size)` calls per scorecard). That costs CPU and churns
the heap, which on glibc means fragmentation and RSS that never shrinks.

install_font_cache() swaps `ImageFont.truetype` for a wrapper that keeps fonts per
(path, size, index, encoding, layout_engine). Every caller in the repo goes through
the module attribute, so none of them needs to change. The cache is per thread,
because renders run on worker threads and a FreeType face should not be shared
between threads. Fonts given as file objects or bytes are never cached.
"""
import inspect
import os
import threading
from collections import OrderedDict

from PIL import ImageFont

_original = None
_maxsize = 64
_local = threading.local()
_all_caches = []                  # every thread's cache, for font_cache_entries()
_all_lock = threading.Lock()


def _cache():
    c = getattr(_local, "fonts", None)
    if c is None:
        c = _local.fonts = OrderedDict()
        with _all_lock:
            _all_caches.append(c)
    return c


def _cached_truetype(*args, **kwargs):
    try:
        bound = _signature.bind(*args, **kwargs)
    except TypeError:
        return _original(*args, **kwargs)   # let Pillow raise its own error
    bound.apply_defaults()
    a = bound.arguments
    font = a.get("font")
    if not isinstance(font, (str, os.PathLike)):
        return _original(*args, **kwargs)
    key = (os.fspath(font), a.get("size"), a.get("index"), a.get("encoding"), a.get("layout_engine"))
    cache = _cache()
    hit = cache.get(key)
    if hit is not None:
        cache.move_to_end(key)
        return hit
    f = _original(*args, **kwargs)
    cache[key] = f
    if len(cache) > _maxsize:
        cache.popitem(last=False)
    return f


def install_font_cache(maxsize: int = 64) -> None:
    """Route ImageFont.truetype through the per-thread cache. Safe to call twice."""
    global _original, _signature, _maxsize
    if _original is not None:
        return
    _maxsize = maxsize
    _original = ImageFont.truetype
    _signature = inspect.signature(_original)
    ImageFont.truetype = _cached_truetype


def font_cache_entries() -> int:
    """Fonts currently cached, summed over every thread."""
    with _all_lock:
        return sum(len(c) for c in _all_caches)
