"""Emoji image download and cache."""
from core import memory as _mem
import hashlib
from PIL import Image



# Decoded, resized emoji images, so a scorecard does not re-download and re-decode the
# same team emoji on every render. Bounded by bytes (8 MB) rather than entries because
# sizes vary per caller. Failures are not cached: the next render simply tries again.
_EMOJI_IMG_CACHE = _mem.ByteLRU(8 * 1024 * 1024, lambda im: im.width * im.height * len(im.getbands()))


def _fetch_emoji_img(emoji_str: str, size: int = 72):
    """Download a Discord custom emoji or Unicode emoji as PIL RGBA Image. Returns None on failure."""
    if not emoji_str:
        return None
    s = emoji_str.strip()
    key = (s if len(s) <= 200 else hashlib.sha1(s.encode()).hexdigest(), size)
    hit = _EMOJI_IMG_CACHE.get(key)
    if hit is not None:
        return hit.copy()   # callers get their own image; the cached one stays pristine
    img = _download_emoji_img(s, size)
    if img is not None:
        _EMOJI_IMG_CACHE.put(key, img)
        return img.copy()
    return None


def _download_emoji_img(emoji_str: str, size: int):
    """Uncached fetch behind _fetch_emoji_img."""
    import re as _re, requests as _req, io as _io2
    emoji_str = emoji_str.strip()
    try:
        # Base64 data URI (stored from attachment upload - never expires)
        if emoji_str.startswith("data:image/"):
            import base64 as _b64
            _data = emoji_str.split(",", 1)[1]
            return Image.open(_io2.BytesIO(_b64.b64decode(_data))).convert("RGBA").resize((size, size), Image.LANCZOS)
        # Custom Discord emoji <:name:id> or <a:name:id>
        m = _re.match(r'<(a?):(\w+):(\d+)>', emoji_str)
        if m:
            ext = "gif" if m.group(1) == "a" else "png"
            url = f"https://cdn.discordapp.com/emojis/{m.group(3)}.{ext}"
            resp = _req.get(url, timeout=5)
            if resp.status_code == 200:
                pil_img = Image.open(_io2.BytesIO(resp.content))
                if hasattr(pil_img, "seek"):
                    try: pil_img.seek(0)
                    except EOFError: pass
                return pil_img.convert("RGBA").resize((size, size), Image.LANCZOS)

        # Direct image URL
        if emoji_str.startswith("http://") or emoji_str.startswith("https://"):
            resp = _req.get(emoji_str, timeout=5)
            if resp.status_code == 200:
                return Image.open(_io2.BytesIO(resp.content)).convert("RGBA").resize((size, size), Image.LANCZOS)
            return None

        # Plain text / :shortcode: with no ID - can't resolve without guild context
        if all(ord(c) < 128 for c in emoji_str):
            return None
        # Unicode emoji -> Twemoji CDN (skip variation selectors and ZWJ)
        codepoints = "-".join(
            f"{ord(c):x}" for c in emoji_str
            if ord(c) not in (0xFE0F, 0xFE0E, 0x200D) and ord(c) > 0x7F
        )
        if not codepoints:
            return None
        for twurl in [
            f"https://cdn.jsdelivr.net/gh/twitter/twemoji@v14.0.2/assets/72x72/{codepoints}.png",
        ]:
            try:
                resp = _req.get(twurl, timeout=5)
                if resp.status_code == 200:
                    return Image.open(_io2.BytesIO(resp.content)).convert("RGBA").resize((size, size), Image.LANCZOS)
            except Exception:
                continue
    except Exception as _e:
        print(f"Emoji fetch failed ({emoji_str}): {_e}")
    return None
