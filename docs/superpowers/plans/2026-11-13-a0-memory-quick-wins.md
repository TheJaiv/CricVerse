# A0 Memory Quick Wins Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Cut the Python bot's resident memory on Render with small, low-risk changes, and give the owner a `cv memstats` command to see the effect without a shell.

**Architecture:** Three small new helpers (`core/memory.py`, `core/fonts.py`, a rewritten `core/keep_alive.py`) plus surgical edits in `bot.py`. Glibc arena cap and periodic `malloc_trim` attack fragmentation; Flask is replaced by a stdlib HTTP server; fonts are cached per thread; the bot's emoji fetch reuses the owner's cached URL fetcher; discord.py stops caching messages.

**Tech Stack:** Python 3 (local 3.14), discord.py, Pillow, ctypes, stdlib `http.server`.

**Spec:** `docs/superpowers/specs/2026-11-13-cricverse-lite-design.md` (section 5, A0)

**Plan series:** this is plan 1. Next plans, in order: A5 CI, A1 cog split, A3 render executor, A2 hybrid slash, A4 hosting hygiene, A6 sharding; Project B plans start with B0-B2 alongside A1.

## Global Constraints

- Never `git push`. Work on local branch `a0-memory` in a worktree; the owner pushes when everything is done.
- The owner has uncommitted edits in `bot.py`, `career/career_manager.py`, `career/career_match.py`, `career/condition.py`, `league/tournament_manager.py`, `tools/career_flow_test.py`. This plan builds on top of them (see Workspace setup). Do not change the owner's new code in `career/career_manager.py` (authoritative careers cache) or `_fetch_url_bytes` in `league/tournament_manager.py`.
- Every `cv` command keeps its name, arguments and output.
- Allocator calls are Linux-only; on macOS/Windows they are silent no-ops.
- Tests follow the repo's script style (`ok(cond, label)` + PASS counter, run as `python3 tools/<name>.py` from repo root, `CRICVERSE_STATS_LOCAL_ONLY=1`, no `MONGO_URI`).
- All 7 existing suites pass at the end: `tools/career_flow_test.py`, `tools/custom_flow_test.py`, `tools/dummy_flow_test.py`, `tools/ipl_flow_test.py`, `tools/over_impact_flow_test.py`, `tools/rating_league_test.py`, `tools/tbecs_flow_test.py`.
- After code changes, run `graphify update .` (project rule).

## Review Focus

1. Bot started on the owner's Mac (no glibc): allocator setup and the trim loop must do nothing and never crash. Pinned in Task 1.
2. `$PORT` already in use, or bind fails: the bot must log and keep running, not die. Pinned in Task 2.
3. Render or an uptime monitor pinging with `HEAD` or a path other than `/`: answer 200, not 404/501. Pinned in Task 2.
4. A font loaded from a file object (`BytesIO`) rather than a path: must bypass the cache, not crash on an unhashable key or reuse a consumed stream. Pinned in Task 3.
5. An exception inside the trim loop: `tasks.loop` stops for good on an unhandled exception, so the loop body must swallow and log. Pinned in Task 4.

---

## Workspace setup (before Task 1)

- [ ] Invoke `superpowers:using-git-worktrees`. Create worktree `../CricVerse-a0` on new branch `a0-memory` from `HEAD`.
- [ ] Snapshot the owner's uncommitted edits into the worktree and commit them as the branch's first commit, so this work builds on them:

```bash
cd "/Users/jaiv/Coding/Discord Bots coding/CricVerse"
git diff > /private/tmp/claude-501/-Users-jaiv-Coding-Discord-Bots-coding-CricVerse/6e2b4a75-12cf-42be-adf3-6a55c2a12826/scratchpad/owner-wip.patch
cd ../CricVerse-a0
git apply /private/tmp/claude-501/-Users-jaiv-Coding-Discord-Bots-coding-CricVerse/6e2b4a75-12cf-42be-adf3-6a55c2a12826/scratchpad/owner-wip.patch
git add -A && git commit -m "Snapshot of owner's uncommitted work (2026-11-13) as base for A0"
```

- [ ] Baseline: run all 7 suites in the worktree. Expected: all pass. Record any that fail before changes; they are not this plan's to fix.

---

### Task 1: Allocator tuning and RSS readout (`core/memory.py`)

**Files:**
- Create: `core/memory.py`
- Create: `tools/memory_test.py`
- Modify: `bot.py:1` (insert before `import discord`)

**Interfaces:**
- Produces:
  - `tune_allocator(arena_max: int = 2) -> bool`: on Linux calls glibc `mallopt(M_ARENA_MAX=-8, arena_max)` via `ctypes.CDLL("libc.so.6")`; returns True on success. Returns False on non-Linux or any failure. Never raises.
  - `trim() -> bool`: on Linux calls `malloc_trim(0)`; returns True if called. False elsewhere. Never raises.
  - `rss_mb() -> float | None`: current RSS in MB from `/proc/self/statm` (resident pages × `os.sysconf("SC_PAGE_SIZE")`); None when `/proc` is missing.
  - `peak_rss_mb() -> float | None`: `resource.getrusage(RUSAGE_SELF).ru_maxrss` scaled to MB (bytes on macOS, KB on Linux); None if `resource` is missing (Windows).
  - `format_report(rows: list[tuple[str, object]]) -> str`: one `label: value` line per row, labels left-aligned to the longest label, wrapped in a ```` ``` ```` code block.

- [ ] **Step 1: Write the failing test** in `tools/memory_test.py` (script style, copy the `ok()`/PASS header from `tools/rating_league_test.py`):

```python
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
```

- [ ] **Step 2: Run it.** `python3 tools/memory_test.py`. Expected: `ModuleNotFoundError: No module named 'core.memory'`.
- [ ] **Step 3: Implement `core/memory.py`** with the five functions above. Module docstring explains why: thread pool + Pillow buffers fragment glibc arenas, so RSS grows and never returns to the OS.
- [ ] **Step 4: Run it.** Expected: `ALL 6 CHECKS PASSED`.
- [ ] **Step 5: Wire into `bot.py`.** Insert as the first two lines, above `import discord` (must run before any thread exists):

```python
from core.memory import tune_allocator
tune_allocator()   # cap glibc malloc arenas before any thread starts (Linux only)
```

- [ ] **Step 6: Commit.** `git add core/memory.py tools/memory_test.py bot.py && git commit -m "perf: cap glibc malloc arenas and add RSS helpers"`

### Task 2: Flask-free keep-alive (`core/keep_alive.py`)

**Files:**
- Modify: `core/keep_alive.py` (full rewrite)
- Modify: `requirements.txt` (remove `Flask`)
- Test: `tools/memory_test.py` (append)

**Interfaces:**
- Produces: `keep_alive(port: int | None = None) -> http.server.HTTPServer | None`. Same name as before, so `bot.py:19106` is unchanged. Port defaults to `int(os.environ.get("PORT", 8080))`. Binds `0.0.0.0`, serves on a daemon thread, returns the server. If binding fails, prints `Keep-alive server failed to bind :{port}: {e}` and returns None.
- Handler: `GET` and `HEAD` on any path return 200, `text/plain`, body `Cricket Bot is alive and running!` (same text as before; HEAD sends no body). `log_message` is silenced so uptime pings don't flood Render logs.

- [ ] **Step 1: Append failing tests** to `tools/memory_test.py` (before the final print):

```python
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
ok("flask" not in open("core/keep_alive.py").read().lower(), "keep_alive: no Flask import")
```

- [ ] **Step 2: Run.** Expected: FAIL on the `HEAD`/any-path checks (Flask version answers 404 for `/healthz`) or on `keep_alive(port)` signature.
- [ ] **Step 3: Rewrite `core/keep_alive.py`** with `http.server.HTTPServer` + a `BaseHTTPRequestHandler` subclass, served via `threading.Thread(target=srv.serve_forever, daemon=True)`. Remove `Flask` from `requirements.txt`.
- [ ] **Step 4: Run.** Expected: `ALL 12 CHECKS PASSED`.
- [ ] **Step 5: Commit.** `git commit -am "perf: replace Flask keep-alive with stdlib HTTP server"`

### Task 3: Per-thread font cache (`core/fonts.py`)

**Files:**
- Create: `core/fonts.py`
- Modify: `bot.py` (after `from PIL import Image, ImageDraw, ImageFont, ImageStat`, line ~17 once Task 1 lines are added)
- Test: `tools/memory_test.py` (append)

**Interfaces:**
- Produces:
  - `install_font_cache(maxsize: int = 64) -> None`: replaces `PIL.ImageFont.truetype` with a wrapper. Idempotent (a second call does nothing). Normalises arguments to the key `(font, size, index, encoding, layout_engine)` using Pillow's own signature `truetype(font=None, size=10, index=0, encoding="", layout_engine=None)`. Caches only when `font` is a `str` or `os.PathLike`; anything else (file objects, bytes) goes straight to the original. Cache is per thread (`threading.local`), each an LRU of `maxsize` entries (`collections.OrderedDict`). Reason for per-thread: renders already run in worker threads and FreeType faces should not be shared across threads.
  - `font_cache_entries() -> int`: total cached fonts across all threads (keep a lock-guarded list of the per-thread dicts).
- Works for every caller because they all call `ImageFont.truetype(...)` as a module attribute (checked: no `from PIL.ImageFont import truetype` in the repo).

- [ ] **Step 1: Append failing tests:**

```python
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
```

- [ ] **Step 2: Run.** Expected: `ModuleNotFoundError: No module named 'core.fonts'`.
- [ ] **Step 3: Implement `core/fonts.py`.**
- [ ] **Step 4: Run.** Expected: `ALL 17 CHECKS PASSED`.
- [ ] **Step 5: Wire into `bot.py`** directly after the PIL import line:

```python
from core.fonts import install_font_cache
install_font_cache()
```

- [ ] **Step 6: Commit.** `git commit -am "perf: cache TrueType fonts per thread"`

### Task 4: Bot wiring: message cache, typing intents, trim loop, emoji fetch, `cv memstats`

**Files:**
- Modify: `bot.py` — `CricketBot.__init__` (~L372), loops section (~L606-640), `on_ready` (~L687-710), `_fetch_emoji_img` (~L2490), `PrefixCog` right after the `sync` command (~L13232)

**Interfaces:**
- Consumes: `core.memory.trim`, `rss_mb`, `peak_rss_mb`, `format_report` (Task 1); `core.fonts.font_cache_entries` (Task 3); owner's `league.tournament_manager._fetch_url_bytes(url: str) -> bytes | None` and `_LOGO_BYTES: dict[str, bytes]`; `career.career_manager.CAREER_CACHE`.
- Produces: `cv memstats [trim]` owner command.

- [ ] **Step 1: `CricketBot.__init__`.** Add `intents.typing = False` (bot never reads typing events) and pass `max_messages=None` to `super().__init__` (checked: no `reaction_add`/`on_message_edit`/`on_message_delete`/`cached_messages` use, so the message cache is never read).
- [ ] **Step 2: Trim loop.** Next to `reap_idle_matches`:

```python
@tasks.loop(minutes=5)
async def memory_trim():
    """Hand freed heap back to the OS (glibc keeps it otherwise). Linux only."""
    try:
        await asyncio.to_thread(trim)
    except Exception as e:      # an unhandled error would stop the loop for good
        print(f"memory_trim error (ignored): {e}")
```

Start it in `on_ready` with the same `if not memory_trim.is_running(): memory_trim.start()` pattern as the other loops.
- [ ] **Step 3: `_fetch_emoji_img` in `bot.py`.** Replace its three `_req.get(...)` downloads with `data = _fetch_url_bytes(url)` (import from `league.tournament_manager` at the existing import line 41), then `Image.open(io.BytesIO(data))` when `data` is not None. Keep the base64 branch and the return-None-on-failure behaviour. Drop the now-unused `requests as _req` local import.
- [ ] **Step 4: `cv memstats`.** In `PrefixCog` after `sync_commands`:
  - `@commands.command(name="memstats", help="[OWNER] Memory use and cache sizes. `memstats trim` returns freed memory to the OS first.\nUsage: memstats [trim]")`
  - Non-owner: `await ctx.send("❌ Owner only.")` (same check as `sync`: `ctx.author.id not in OWNER_IDS`).
  - If the argument is `trim`, `await asyncio.to_thread(trim)` first.
  - Rows for `format_report`: `RSS now` (`rss_mb()` as `"{:.1f} MB"`, or `n/a (not Linux)`), `Peak RSS`, `Threads` (`threading.active_count()`), `Guilds` (`len(self.bot.guilds)`), `Cached messages` (`len(self.bot.cached_messages)`), `Careers cached` (`len(CAREER_CACHE)`), `Logo cache` (`len(_LOGO_BYTES)` entries and their total bytes in MB), `Fonts cached` (`font_cache_entries()`), `Active matches` (length of the bot's active-match dict; find its name in `bot.py`), `Python objects` (`len(gc.get_objects())`).
  - Send the `format_report(...)` string.
- [ ] **Step 5: Verify.** `python3 -c "import ast,sys; ast.parse(open('bot.py').read())"` passes. Run the 7 suites plus `tools/memory_test.py`; all pass. Import check: `CRICVERSE_STATS_LOCAL_ONLY=1 python3 -c "import bot"` prints no traceback (it must not log in: `bot.run` is under `__main__`).
- [ ] **Step 6: Commit.** `git commit -am "perf: drop message cache, add trim loop, cache bot emoji fetch, add cv memstats"`

### Task 5: Finish

- [ ] Run `graphify update .` in the worktree.
- [ ] Update `docs/superpowers/specs/2026-11-13-cricverse-lite-design.md` A0 so it matches what was built (stdlib keep-alive, careers LRU dropped, `requests` kept).
- [ ] Write `docs/RENDER.md` with the one dashboard step for this release: add env var `MALLOC_ARENA_MAX=2` (belt and braces with `tune_allocator`), and how to read `cv memstats` before and after.
- [ ] Commit. Do not push.
