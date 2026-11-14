# A3 Render Pool Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Every Pillow render and every blocking Mongo call made from async code runs off the event loop, with renders capped at two at a time.

**Architecture:** A new `core/render_pool.py` owns one `ThreadPoolExecutor` (2 workers by default) and an `await run_render(fn, *args, **kwargs)` helper. Every direct render call inside an `async def` becomes `await run_render(...)`, including the career live renders that already use `asyncio.to_thread` (so they count against the same cap). The few Mongo reads and writes still made on the loop move to `asyncio.to_thread`. A static guard test pins both rules so a new direct call fails CI.

**Tech Stack:** Python 3.11 (CI) / 3.14 (local), asyncio, concurrent.futures, Pillow 12, discord.py 2.x. No new dependencies.

**Spec:** `docs/superpowers/specs/2026-11-13-cricverse-lite-design.md`, section "A3. Rendering off the event loop".

## Global Constraints

- Render pool: `ThreadPoolExecutor(max_workers=2)`; `CRICVERSE_RENDER_WORKERS` env var overrides the count (non-integer or < 1 falls back to 2).
- Blocking pymongo calls on the loop move to `asyncio.to_thread` (default executor; I/O, not capped).
- No new dependencies. Suites must pass on Python 3.11 and 3.14: `python3 tools/run_tests.py`.
- Do not edit owner work in progress: `career/career_manager.py`, and `_fetch_url_bytes` / `_LOGO_BYTES` in `league/tournament_manager.py`. Call sites elsewhere in `league/tournament_manager.py` may change.
- Hand edits to generated `cricverse/` files are allowed; `tools/split_bot.py --check` stops being a gate once they land (the merge-forward tool is separate work, see Notes).
- Never push. Commits end with the `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>` trailer.

## Review Focus

1. Two renders at once share caches: `career/ui/theme.py` `_FONT_CACHE` hands the same FreeType face to both workers, `_THEME_LOGO_CACHE` and `_LOGO_BYTES` are plain dicts. Expected: identical images, no exceptions. Test: `test_shared_theme_fonts_from_two_threads` (Task 1).
2. A tournament dict changed by another command while its table renders on a worker. Expected: the render's exception reaches the awaiting command, whose existing `try/except` handles it; nothing else breaks. Test: `test_error_reaches_caller` (Task 1).
3. A burst of renders (tournament end posts five tables while matches finish). Expected: at most two run, the rest queue, the bot keeps answering. Tests: `test_at_most_two_at_once`, `test_loop_stays_responsive` (Task 1).
4. A render that runs before an interaction's first response now may wait in the queue and miss Discord's 3-second window ("Unknown interaction", 10062). Expected: no new 10062 errors. Check: the undeferred-site report in Task 2 Step 5.
5. A converted call missing `await` passes a coroutine to `discord.File` and fails only on that code path at runtime. Expected: impossible to commit. Test: `run_render` must be awaited (Task 2 guard).

---

### Task 1: The render pool

**Files:**
- Create: `core/render_pool.py`
- Create: `tools/render_pool_test.py`
- Modify: `docs/RENDER.md` (environment variable table or list: add `CRICVERSE_RENDER_WORKERS`)

**Interfaces:**
- Produces: `RENDER_WORKERS: int`; `async def run_render(fn, /, *args, **kwargs)` returns `fn(*args, **kwargs)` computed on a thread named `render_N`, copying the caller's contextvars; exceptions re-raise in the caller unchanged.

- [ ] **Step 1: Write the failing tests** in `tools/render_pool_test.py` (house style: `ok(cond, label)` counters, `ALL N CHECKS PASSED`, exit 1 on any failure; each test is a coroutine run with `asyncio.run`):
  - `test_returns_value_and_kwargs`: `await run_render(lambda a, b=0: a + b, 2, b=3) == 5`.
  - `test_runs_on_render_thread`: `threading.current_thread().name` inside the job starts with `"render"`.
  - `test_at_most_two_at_once`: 6 jobs, each `time.sleep(0.2)` while a lock-guarded counter tracks the peak; peak `== 2`, wall time `>= 0.55`.
  - `test_loop_stays_responsive`: one pure-Python busy job of 0.5 s; a heartbeat coroutine doing `await asyncio.sleep(0.05)` counts at least 5 ticks before the job returns.
  - `test_error_reaches_caller`: job raises `ValueError("table changed")`; caller catches `ValueError` with that message.
  - `test_context_vars_copied`: a `ContextVar` set in the coroutine is read inside the job.
  - `test_worker_count_from_env`: subprocess `python3 -c "import core.render_pool as p; print(p.RENDER_WORKERS)"` prints `3` with `CRICVERSE_RENDER_WORKERS=3`, `2` with `abc`, `2` with `0`, `2` unset.
  - `test_shared_theme_fonts_from_two_threads`: render text with `career.ui.theme.font(40)` onto a fresh `Image.new("RGBA", (800, 100))` 30 times in each of 2 threads at once; every result's `tobytes()` equals a render done alone first; no exceptions.

- [ ] **Step 2: Run to verify it fails**
  Run: `python3 tools/render_pool_test.py`
  Expected: `ModuleNotFoundError: No module named 'core.render_pool'`

- [ ] **Step 3: Implement `core/render_pool.py`**
  `RENDER_WORKERS` read once at import. One module-level `ThreadPoolExecutor(max_workers=RENDER_WORKERS, thread_name_prefix="render")`. `run_render` = `loop.run_in_executor(pool, functools.partial(contextvars.copy_context().run, fn, *args, **kwargs))`, the same shape as `asyncio.to_thread`. Module docstring says why: Pillow text drawing holds the GIL, so the pool frees the loop between bytecode slices, and two workers cap peak render memory (each render holds full-size RGBA canvases).

- [ ] **Step 4: Run to verify it passes**
  Run: `python3 tools/render_pool_test.py` and `$PY311 tools/render_pool_test.py` (`$PY311` = the 3.11 venv in the scratchpad)
  Expected: `ALL 15 CHECKS PASSED` (or the real count) on both.

- [ ] **Step 5: Document** `CRICVERSE_RENDER_WORKERS` in `docs/RENDER.md` next to `MALLOC_ARENA_MAX`: default 2; raising it trades memory for throughput.

- [ ] **Step 6: Commit**
  ```bash
  git add core/render_pool.py tools/render_pool_test.py docs/RENDER.md
  git commit -m "perf: add a two-thread render pool for Pillow work"
  ```

### Task 2: Every render goes through the pool

**Files:**
- Create: `tools/render_offload_test.py`
- Modify (call sites, from the A3 scan): `cricverse/cogs/tournament.py`, `league/tournament_manager.py`, `cricverse/match/flow.py`, `career/career_ui.py`, `cricverse/career_matches.py`, `cricverse/cogs/career.py`, `career/live.py`, `cricverse/slash_match.py`, `cricverse/cogs/base.py`, `cricverse/test_match.py`, `cricverse/views/over_hub.py`

**Interfaces:**
- Consumes: `run_render` (Task 1).
- Produces: `tools/render_offload_test.py` with `RENDERERS: tuple[str, ...]`, `SCAN_DIRS = ("cricverse", "league", "career", "core", "engine")`, and `scan_source(text: str, path: str) -> list[str]` returning problem lines `"path:line name: reason"`. Task 3 adds a second name list to the same file.

- [ ] **Step 1: Write the guard test.** `RENDERERS` = the 26 names from the scan: `generate_scorecard_from_data, generate_t20wc_points_table, generate_tbecs_super20_table, generate_final_score_image, render_career_card, render_live_card, generate_t20wc_knockouts_image, compress_logo_bytes, generate_tbecs_scorecard_from_data, generate_ccodi_scorecard_from_data, generate_tournament_score_image, generate_theme_points_table, generate_t20wc_super8_table, generate_tbecs_group_table, generate_tbecs_bracket, _career_summary_image, generate_test_summary_image, render_wagon_wheel, render_manhattan, build_replay_gif, build_drs_gif, tbecs_fill_default_identity, generate_ccodi_points_table, generate_t20wc_match_banner, _theme_logo_bytes, generate_theme_fixtures_image`. A call matches by bare name or attribute name (`BC.render_live_card`). Rules, each a problem line:
  - a matching call in the own body of an `async def` (bodies of nested `def`/`lambda` excluded): "renders on the event loop";
  - a matching name as the callable of `asyncio.to_thread(...)` or `run_in_executor(_, ...)`: "use run_render so the cap applies";
  - a `run_render(...)` call whose parent node is not `ast.Await`: "run_render must be awaited";
  - a name in `RENDERERS` with no `def` anywhere in `SCAN_DIRS`: "renderer renamed or removed; update RENDERERS".
  Self-checks on literal sources first: direct call in `async def` is flagged; same call in a nested `def` is not; `await run_render(f, x)` passes; bare `run_render(f, x)` is flagged; `asyncio.to_thread(render_live_card, s)` is flagged. Then the real tree: zero problems.

- [ ] **Step 2: Run to verify it fails**
  Run: `python3 tools/render_offload_test.py`
  Expected: the self-checks pass and the tree check FAILS listing about 60 sites (for example `cricverse/match/flow.py:590 generate_final_score_image: renders on the event loop`).

- [ ] **Step 3: Convert every listed site.** Rules:
  - `x = R(a, b)` becomes `x = await run_render(R, a, b)`; attribute callables pass through (`run_render(BC.render_live_card, state)`).
  - Inside an expression (`discord.File(R(a), filename=...)`, list `.append(discord.File(fp=R(t), ...))`) put `await run_render(R, a)` in place; no hoisting needed.
  - The conditional at `cricverse/match/flow.py:677` becomes `await run_render(generate_tournament_score_image if <cond> else generate_final_score_image, match)`.
  - `asyncio.to_thread(R, ...)` in `career/live.py` becomes `run_render(R, ...)`, keeping the `await`.
  - Add `from core.render_pool import run_render` to each edited module's imports.

- [ ] **Step 4: Run to verify it passes**
  Run: `python3 tools/render_offload_test.py`
  Expected: `ALL N CHECKS PASSED`, zero tree problems.

- [ ] **Step 5: Undeferred-site report (Review Focus 4).** Extend the guard script with `--report`: for each `await run_render(...)` in an `async def` that has an `interaction` parameter, print the site when no `defer(` or `response.` call appears on an earlier line of that function. Run `python3 tools/render_offload_test.py --report`. For each printed site, rule in the ledger: either the render already ran before the first response before this change (latency only grows when two renders are busy) or add `await interaction.response.defer()` before it. Expected: every printed site has a ledger line.

- [ ] **Step 6: Run all suites**
  Run: `python3 tools/run_tests.py`
  Expected: `14/14 suites passed` (12 existing + the two new ones).

- [ ] **Step 7: Commit**
  ```bash
  git add tools/render_offload_test.py <edited modules>
  git commit -m "perf: run every Pillow render on the render pool, off the event loop"
  ```

### Task 3: Blocking Mongo calls off the loop, and as-built notes

**Files:**
- Modify: `tools/render_offload_test.py` (add the DB rule)
- Modify: `cricverse/cogs/stats.py:73,83,92`, `cricverse/conditions.py:123`, `cricverse/cogs/career.py:373`
- Modify: `docs/superpowers/specs/2026-11-13-cricverse-lite-design.md` (A3 "As built")

**Interfaces:**
- Consumes: `scan_source` and its rule structure (Task 2).

- [ ] **Step 1: Add the DB rule to the guard.** `BLOCKING_DB = ("available_formats", "_conditions_embed", "delete_career", "overview", "pitch_summary", "combo")` plus the attribute call `cstats.reset`. A direct call in the own body of an `async def` is a problem: "blocking Mongo call on the event loop; use asyncio.to_thread". Passing them to `asyncio.to_thread` is allowed. Self-check: `ok = cstats.reset()` in an `async def` is flagged, `await asyncio.to_thread(cstats.reset)` is not.

- [ ] **Step 2: Run to verify it fails**
  Run: `python3 tools/render_offload_test.py`
  Expected: FAIL listing the five sites: `cricverse/cogs/stats.py:73`, `:83`, `:92`, `cricverse/conditions.py:123`, `cricverse/cogs/career.py:373`.

- [ ] **Step 3: Convert** each to `await asyncio.to_thread(fn, *args)`, e.g. `ok = await asyncio.to_thread(CM.delete_career, target.id)`.

- [ ] **Step 4: Run to verify it passes**, then all suites
  Run: `python3 tools/render_offload_test.py && python3 tools/run_tests.py`
  Expected: `ALL N CHECKS PASSED`, then `14/14 suites passed`.

- [ ] **Step 5: As-built note** in the spec's A3 section: pool size and env var, the renderer list lives in `tools/render_offload_test.py`, career live renders moved from the default executor onto the pool, the Mongo sites moved, what was left on the loop and why (`get_career` hits Mongo only on a cache miss before the full load and lives in owner code; `tbecs_forget_match` runs only on a revert).

- [ ] **Step 6: Commit**
  ```bash
  git add tools/render_offload_test.py cricverse/cogs/stats.py cricverse/conditions.py cricverse/cogs/career.py docs/superpowers/specs/2026-11-13-cricverse-lite-design.md
  git commit -m "perf: move the remaining blocking Mongo calls off the event loop"
  ```

## Notes

- Measured on Pillow 12.2.0: text drawing holds the GIL (2 threads 0.24 s vs 0.27 s sequential); LANCZOS resize releases it (0.74 s vs 1.45 s). The pool's main win is that the loop gets a turn every switch interval instead of freezing for the whole render; resize-heavy renders also run truly in parallel.
- `MALLOC_ARENA_MAX=2` (A0) keeps the two render threads from creating extra malloc arenas.
- Found during recon, out of scope here (A7): `async_save_tournament_to_bin` deep-copies every tournament on the loop and starts a new thread per save, so two saves can finish out of order and the older snapshot can overwrite the newer one in Mongo.
- Merge-forward: once `cricverse/` has hand edits, re-running the splitter over a newer one-file `bot.py` would overwrite them. A tool that splits the old and new `bot.py` and three-way merges into the tree (`git merge-file`) is planned before handover; the README's "Bringing over edits" section changes with it.
