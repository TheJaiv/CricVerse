# CricVerse Lite + Python Hardening — Design

Date: 2026-11-13
Status: reviewed, awaiting owner approval

## 1. Intent

CricVerse runs on **Render, deployed from GitHub** (push to `main` triggers a deploy).
The owner has no shell access to the server. RAM use is driving the hosting bill up,
and every dollar matters.

Two linked projects:

- **Project A: harden the current Python bot.** Memory fixes, split `bot.py` into cogs,
  move to slash commands, take rendering off the event loop, CI, sharding, hosting
  hygiene. This keeps the live bot healthy and cheaper *now*.
- **Project B: CricVerse Lite.** A full A-to-Z rewrite of the bot in Rust, feature-for-
  feature, living in `cricverse-lite/` in this repo. It replaces the Python bot once it
  reaches parity. A **porting map** links every Python module/symbol to its Rust
  counterpart so that later changes can be carried across without archaeology.

Success: the Rust bot runs every feature the Python bot has, on the cheapest Render
instance that fits it, reading and writing the same MongoDB data, with a map that tells
anyone which Rust file to touch when a Python file changes.

## 2. Goals, non-goals, anti-goals

Goals
- Lower RAM on the live Python bot immediately (Project A, phase A0).
- Full feature parity in Rust: every prefix/slash command, every View/Modal/Select flow,
  all three sim engines (T20, ODI, Test), tournaments (T20WC, ACL, IPL, CCODI, TBECS,
  custom, rating league, draft, dummy run), global/conditions stats, subscriptions,
  stadiums, career mode including live card and GIF replays, admin/owner tools, backups.
- Data compatibility: the Rust bot reads and writes the exact Mongo document shapes the
  Python bot uses. Cutover is "stop one, start the other" with no migration.
- A porting map plus a drift check that flags Python changes not yet carried to Rust.

Non-goals
- Pixel-identical images. Rust output must be visually equivalent (same layout, colours,
  fonts, information), not byte-identical.
- Seed-identical live match simulations. Parity there is judged statistically (6.3).
  Seeded content that players can see again later (career fixtures, pathway teams) is
  the exception and must match exactly (6.1, `pyrand`).
- New gameplay features during the port.

Anti-goals (failure even if it "works")
- Running two production bots long term. Python is retired at cutover.
- The Rust bot touching production data before cutover.
- A refactor that silently changes match results or breaks `cv` prefix commands people
  already use.
- Paying for a second Render service during development.

## 3. Constraints

- Owner decisions (2026-11-13): the bot **stays on Render** long term (the Azure VM
  guide in `DEPLOY.md` and `deploy/cricverse.service` are shelved; A4 marks them so),
  and it is in **under ~75 servers**, so the hybrid prefix + slash plan stands. If it
  nears 100 servers before Message Content is approved, A2 moves ahead of A1 and the
  11 `wait_for("message")` flows become modals.
- Hosting is Render via GitHub. Any push to `main` deploys the Python bot. All Project A
  work happens on branches and is merged only after the 7 suites pass.
- No server shell. Every runtime setting must come from code, `render.yaml`, or Render
  dashboard env vars.
- Render web services must bind `$PORT`. Both bots keep a tiny HTTP health endpoint.
- MongoDB Atlas (free M0, no built-in backups). DB name from `MONGO_DB`, default
  `cricket_bot`. Collections: `main` (also holds global stats as a single JSON
  document), `tournaments`, `careers`, `pitch_conditions` (`core/conditions_stats.py`).
- Career fixtures and pathway teams are never stored. Python rebuilds them on every
  command from a seeded `random.Random` (`career/season.py:153`, `bot.py:6903`).
- The owner keeps shipping Python changes (uncommitted edits exist in `bot.py`,
  `career/*`, `league/tournament_manager.py` today).
- Discord limit: **100 global slash commands per app**. 91 prefix + 37 slash today is
  128, so slash commands must be grouped.
- Message Content intent is needed for prefix commands; Discord requires verification
  for it at 100 servers.
- Existing test suites (all headless, run from repo root): `tools/career_flow_test.py`,
  `tools/custom_flow_test.py`, `tools/dummy_flow_test.py`, `tools/ipl_flow_test.py`,
  `tools/over_impact_flow_test.py`, `tools/rating_league_test.py`,
  `tools/tbecs_flow_test.py`. They set `CRICVERSE_STATS_LOCAL_ONLY=1` to keep away from
  production Mongo.

## 4. Approaches considered (Rust side)

1. **Full Rust rewrite, built alongside, cut over at parity.** *(Chosen.)* serenity +
   poise, same Mongo shapes. Lowest RAM (a Rust bot like this typically sits at
   20-60 MB vs 100-300 MB for Python), fits Render's smallest tier. Most work.
2. **Python bot with Rust hot spots via PyO3** (rendering and sims in Rust). Weeks, not
   months, but the Python runtime baseline stays, so savings are partial. Rejected: the
   owner wants the full move and maximum savings.
3. **Another language (Go/Node).** Rejected: owner asked for Rust, and Rust gives the
   lowest memory.

Slash migration approaches:
1. **Hybrid: keep every `cv` prefix command, add grouped slash commands.** *(Chosen.)*
   Nobody's muscle memory breaks; slash gives discoverability and a path off the
   Message Content intent.
2. Slash only. Rejected for now: breaks existing users overnight.

The owner handed over the "how"; these are Claude's calls.

## 5. Project A — Python hardening

Order matters: A0 ships first because it saves money immediately; A1 defines the module
layout that Project B mirrors.

### A0. Memory quick wins (one small PR) — built on branch `a0-memory`
What shipped (plan: `docs/superpowers/plans/2026-11-13-a0-memory-quick-wins.md`):
- Allocator: `core/memory.py`. `tune_allocator()` is the first line of `bot.py` and
  calls glibc `mallopt(M_ARENA_MAX=-8, 2)` before any thread starts; a `memory_trim`
  loop calls `malloc_trim(0)` every 5 minutes. Both are Linux-only no-ops elsewhere.
  Reason: 44 `asyncio.to_thread` call sites plus Pillow buffers fragment glibc arenas,
  so RSS climbs and never shrinks. Owner also sets `MALLOC_ARENA_MAX=2` in the Render
  dashboard as belt and braces (`docs/RENDER.md`).
- discord.py: `max_messages=None` (nothing reads the message cache) and
  `intents.typing = False`. Members intent is not enabled in code, so the member cache
  is already small; no member-cache flags needed.
- Keep-alive: Flask replaced by the standard library's threaded HTTP server on a
  daemon thread (`core/keep_alive.py`), 5-second socket timeout so a stalled client
  cannot block health checks; GET and HEAD on any path answer 200. Flask dropped from
  `requirements.txt`. Chosen over an aiohttp server on the bot loop because it needs no
  change to the startup order in `bot.py` and costs about the same.
- Fonts: `core/fonts.py` wraps `ImageFont.truetype` with a per-thread LRU keyed on all
  of Pillow's arguments; file-object fonts bypass it. A loaded font costs about
  0.2 MB, so each thread keeps only 8 and a thread's cache is freed when it exits
  (one shared cache would be smaller, but FreeType faces are not safe to share). Every
  caller already uses the module attribute, so no call site changed.
- Emoji: the bot's `_fetch_emoji_img` keeps decoded, resized emoji in a byte-bounded
  LRU (`core.memory.ByteLRU`, 8 MB) and hands callers a copy, so a scorecard no longer
  downloads and decodes every team emoji on every render. Failed downloads are not
  cached, so they retry on the next render as before. Raw bytes are deliberately not
  cached: animated emoji can be hundreds of KB each. Making the download async with
  aiohttp belongs to A3.
- `cv memstats [trim]` (alias `cv mem`), owner only: RSS, peak RSS, threads, guilds,
  cached messages, careers cached, logo URL cache, emoji image cache, fonts cached,
  active matches.

Dropped from A0, with reasons:
- Lazy careers LRU: the owner's own in-progress change made `CAREER_CACHE` the
  authoritative in-memory store with a background snapshot writer. Evicting from it
  would break that design, so career memory is left to the owner's version.
- Closing `Image.open` results: Pillow frees them when the last reference goes; the
  bigger win (fragmentation) is handled by the allocator changes. Revisit in A3 if
  `cv memstats` still shows growth.

### A1. Split `bot.py` into cogs
`bot.py` (19,112 lines) becomes a thin entry point. Target layout:

```
bot.py                  # entry: build bot, load extensions, run
cricverse/
  state.py              # shared runtime state (active matches per channel, setup states, timers)
  models/match.py       # BatterStats, BowlerStats, InningsState, CricketMatch, ClubMatch
  render/               # all Pillow functions, grouped: scorecard.py, tables.py, cards.py, emoji.py, fonts.py
  views/                # discord.ui Views/Modals, grouped by feature
  cogs/match.py         # play/setup/toss/bowling/batting/DRS/super over/test match
  cogs/tournament.py    # TournamentCog + tournament commands
  cogs/draft.py         # draft mode, dummy run, rating league
  cogs/career.py
  cogs/stats.py         # global stats, conditions, leaderboards, player cards
  cogs/admin.py         # owner/admin, CSV sync, import/export, backups
```
Rules: pure moves first (no behaviour change), one cog per PR, all 7 suites green after
each move. Test suites that import `bot` keep working via re-exports in `bot.py` until
they are pointed at the new modules. Existing `league/`, `career/`, `engine/`, `core/`
packages stay where they are.

As built: one generated move instead of one cog per PR. `tools/split_bot.py` reads
the one-file `bot.py` from git and writes `cricverse/` (31 modules by a table of
anchor names, plus 8 files under `cogs/`) and a 242-line `bot.py`; no line inside a function
or class changed except two rewrites (`add_cog(PrefixCog(self))` becomes
`add_prefix_cogs(self)`, and the optimizer worker path climbs to the repo root). It is
tested on fake sources (`tools/split_bot_test.py`, 33 tests) and `--check` confirmed
the tree matched its output at the split. `--merge THEIR_BOT_PY --base COMMIT` carries
edits made to an old one-file `bot.py` into the package with two three-way merges
(one-file level, then per generated file), so neither this branch's pre-split changes
nor later hand edits to the package are lost. Layout differs from the target above: `render/` has
`embeds`, `scorecard`, `full_scorecard`, `emoji`, `themes`, `ccodi`, `tbecs` (fonts
were already in `core/fonts.py`); views are `lobby`, `setup`, `over_hub`,
`global_board`; match flow is `match/flow.py`; the rest are feature modules
(`cricverse/README.md` has the table). `TournamentCog` stays in
`league/tournament_manager.py`. `PrefixCog` became `PrefixCogBase` (helpers and
`cog_after_invoke`, no commands or listeners, because discord.py collects them across
base classes) and six cogs by top-level command: Admin, Match, Stats, Draft, Career,
TournamentPrefix. Modules import earlier modules at the top and bind later modules'
names in a generated `_bind_later_names()` that `cricverse/__init__.py` calls after
loading all of them in the old file order (imports at the bottom of each module fail
when a later module is still loading). `bot.X` still works through a module
`__getattr__` over a name table. Found on the way: under `python bot.py` the lazy
`from bot import` in `core/` and `league/` loaded a second copy of the whole bot, so
the tournament channel-busy and rename-during-match guards never saw live matches;
fixed with a `sys.modules` alias (`tools/entry_test.py`), and those imports now point
at `cricverse.*`. `tools/command_registry_test.py` checks every prefix command (185),
slash command (38), event and listener against a snapshot. Import memory with warm
bytecode: 79.6 MB one-file, 78.9 MB split.

### A2. Slash commands (hybrid)
- Convert prefix commands to `commands.hybrid_command` / `hybrid_group`, grouped by cog
  (`/match ...`, `/tournament ...`, `/draft ...`, `/career ...`, `/stats ...`), keeping
  total global top-level commands well under 100.
- Every existing `cv <name>` keeps working with its current name and arguments (aliases
  where grouping would otherwise rename it).
- Owner/admin commands: slash versions registered **only in the owner's home guild**
  (guild commands don't count toward the global 100) with an owner check. Their prefix
  versions stay.
- Sync strategy: keep the existing hash-based `_sync_commands_if_changed`
  (`bot.py:396`, hash stored in Mongo) and `cv sync`; extend the hash to cover the
  guild-only owner commands.

### A3. Rendering off the event loop
- All ~30 Pillow render functions run in a dedicated `ThreadPoolExecutor(max_workers=2)`
  via `loop.run_in_executor`. Capping workers at 2 caps peak render memory as well as
  stopping freezes.
- Blocking pymongo calls still on the event loop move to `asyncio.to_thread` (same bug
  class as the existing 10062 "Unknown interaction" note).

As built: `core/render_pool.py` holds one `ThreadPoolExecutor` with 2 workers
(`CRICVERSE_RENDER_WORKERS` overrides it) and `await run_render(fn, *args)`, which
copies contextvars and re-raises errors in the caller like `asyncio.to_thread`. 58 render
calls made straight from coroutines (scorecards, points tables, brackets, banners, career
and live cards, logo recompression, default TBECS identities) now go through it, in 11
files. The career live renders that already used `asyncio.to_thread` moved onto the pool
so the two-render cap covers them. Five blocking Mongo calls moved to `asyncio.to_thread`:
the `cv conditions` lookups and its format buttons, `cv conditionsreset`, and
`cv delete_career`. `tools/render_offload_test.py` holds the renderer list and fails on
any new direct render or listed Mongo call in a coroutine, an un-awaited `run_render`,
or a missing import. Measured on Pillow 12.2: text drawing holds the GIL, so two renders
do not draw text in parallel, but the loop now gets a turn every switch interval instead
of freezing for the whole render; resizes release the GIL and do run in parallel.

Left on the loop, on purpose: `CM.get_career` reaches Mongo only on a cache miss before
the full career load and lives in owner code; `tbecs_forget_match` runs only when a
result is reverted. The A0 note about making emoji downloads async with aiohttp is
dropped: those downloads happen inside renders, which now run on the pool, so they no
longer block the loop (a slow download holds one render worker for up to its 5-second
timeout).

### A4. Hosting hygiene (Render)
- No `render.yaml` blueprint: linking one that doesn't exactly match the live service
  can create a second paid service. Instead `docs/RENDER.md` records the dashboard
  settings (service type, instance, build/start commands, health path, env var keys)
  so they are reproducible.
- Error reporting: optional Sentry, enabled only when `SENTRY_DSN` is set (imported
  lazily so it costs no RAM when off).
- Scheduled Mongo backup task inside the bot: weekly, export each collection to gzipped
  JSON and DM it to the owner / post to `LOG_CHANNEL_ID` (Atlas M0 has no backups; a
  Render cron job would cost money).
- Structured logging via `logging` instead of `print`, so Render's log view is
  searchable.

### A5. CI
As built: `tools/run_tests.py` runs every `tools/*_test.py` suite in its own process
from the repo root, with `CRICVERSE_STATS_LOCAL_ONLY=1` and `MONGO_URI` and
`DISCORD_TOKEN` forced empty; 15-minute limit per suite; exit 0 all passed, 1 any
failed, 2 nothing found or unknown suite name. It discovers suites by glob, so a new
suite is covered without editing CI. `.github/workflows/tests.yml` is one job on
Python 3.11 (the `SETUP.md` floor; development is on 3.14) for pushes to `main`, every
PR and manual trigger: install `requirements.txt`, run the runner. Cost controls: no matrix,
30-minute job cap, newer push cancels the older run, Markdown/`docs/`/`graphify-out/`
only pushes skipped. B0 adds `cargo fmt --check`, `cargo clippy`, `cargo test` for
`cricverse-lite/` and the drift check (6.5).

### A6. Sharding
Switch `CricketBot` to subclass `commands.AutoShardedBot`. Under 2,500 guilds this is
one shard, so no extra RAM now; it removes the scramble later.

### A7. Other fixes found during the work
Recorded in the porting map's "known issues" column and fixed in both codebases. Known
so far: blocking `requests` in async paths, whole-collection loads, fonts reloaded per
render.

## 6. Project B — CricVerse Lite (Rust)

### 6.1 Stack
- Rust stable, `tokio`.
- `serenity` 0.12 + `poise` 0.6: one function definition serves both the `cv` prefix
  and the slash command, mirroring A2's hybrid design.
- Components (buttons/selects/modals): `custom_id` routing plus component collectors;
  each Python View becomes a Rust module with a builder and a handler.
- `mongodb` 3.x + `serde`/`bson`. Every document struct carries
  `#[serde(flatten)] extra: bson::Document` so fields the Rust code doesn't know about
  survive a read-modify-write untouched.
- Rendering: `tiny-skia` (shapes, rounded rects, gradients, compositing), `ab_glyph`
  or `cosmic-text` (text with the fonts in `assets/fonts`), `image` (PNG decode/encode,
  Lanczos resize), `gif` (career replays). Emoji via Twemoji/Discord CDN images like
  today, cached.
- `reqwest` for HTTP, `moka` or `lru` for bounded caches.
- Global allocator `mimalloc` to avoid the same fragmentation problem.
- `pyrand` (in-repo crate): an exact port of CPython's `random.Random` (MT19937,
  version-2 string/int seeding, `random`, `getrandbits`, `_randbelow`, `randint`,
  `randrange`, `choice`, `shuffle`, `sample`, `uniform`, `choices`). Used wherever
  Python builds content from a seed (career fixtures, pathway teams), so players see
  the same seasons after cutover. Tested against outputs generated by CPython. Live
  match simulation keeps using an ordinary fast RNG.
- Render work (CPU-bound) runs on `spawn_blocking` behind a semaphore of 2.
- Tiny health endpoint on `$PORT` (`axum` or bare `hyper`).

### 6.2 Layout
```
cricverse-lite/
  Cargo.toml (workspace)
  PORTING_MAP.md
  crates/
    model/      # match/innings/player structs, Mongo document types
    engine/     # t20, odi, test simulation; AI bowler selection
    render/     # scorecards, tables, brackets, cards, GIFs
    league/     # tournaments, draft, rating league, stadiums
    career/
    stats/      # global + conditions stats
    bot/        # poise commands, component handlers, state, health server, main
  tests/        # parity + round-trip tests
```
Rust module boundaries follow the A1 Python layout one-to-one.

### 6.3 Parity rules
- **Data:** round-trip tests load real exported documents (from an owner-provided
  export, never the live DB) into Rust structs and write them back; the result must
  equal the input.
- **Simulation:** a Rust harness and `tools/sim_harness.py` each run N thousand matches
  per format/pitch/weather; mean/std of innings totals, wickets, run rate, result split
  and toss effect must match within agreed tolerances. Python's existing audits
  (`tools/odi_audit.py`, `tools/over_audit.py`, `tools/pitch_audit.py`,
  `tools/toss_advantage.py`) are the reference.
- **Flows:** each Python test suite gets a Rust equivalent before its feature is
  marked done.
- **Images:** side-by-side render of the same state from both bots, reviewed by eye.

### 6.4 Port order (each phase usable on the test bot)
- B0 Scaffold: workspace, CI, health server, login, `PORTING_MAP.md`, drift check.
- B1 Data layer: models, Mongo repos, round-trip tests.
- B2 Engines: T20, ODI, Test sims + statistical parity.
- B3 Match flow: setup, format, captains, impact player, pitch/weather, toss, bowling/
  batting/fielding/DRS views, super over, Test match views, text scorecards.
- B4 Rendering: scorecards, tables, brackets, banners, player cards, themes.
- B5 Leagues: tournament manager (all event types), custom tournaments, rating league,
  TBECS, draft mode, dummy run, stadiums.
- B6 Stats: global stats, conditions stats, leaderboards, subscriptions.
- B7 Career: career manager, season, clubs, economy, live card, GIF replays.
- B8 Admin: owner commands, CSV sync, import/export, backups, help.
- B9 Cutover (below).

Overlap with Project A: B0-B2 touch only `engine/`, `core/`, `league/`, `career/`,
which A1 does not move, so they run in parallel with A1. Map rows for `bot.py` code
are created only after A1 lands, keyed by the new `cricverse/` paths. B3 onward
starts after A1.

Working agreement during A1: the owner commits their in-progress edits first; each
cog move is one small PR merged the same day; the owner avoids editing `bot.py` on
that day.

### 6.5 Porting map and drift check
`cricverse-lite/PORTING_MAP.md` has one row per Python unit (module, or symbol for big
modules):

| Python (path:symbol) | Rust (crate/path:item) | Status | Synced at commit | Notes / known issues |

Status is one of `todo`, `ported`, `parity-verified`. A script
(`tools/port_drift.py`) reads the map, runs `git log <synced-commit>..HEAD -- <python
path>` for each row, and lists rows whose Python side changed since last sync. CI runs
it and prints the list (warning, not failure). Carrying a change across means: port it,
bump that row's commit.

### 6.6 Development safety and cost
- A separate Discord application ("CricVerse Lite Test", free) with its own token.
- A separate Mongo database (e.g. `cricket_bot_lite`) seeded from an export of
  production. The Rust bot never points at `cricket_bot` before cutover.
- Development and testing run locally (`cargo run`) on the owner's Mac. No second
  Render service until cutover.

### 6.7 Cutover
1. Freeze Python features for the cutover window; drift check must be empty.
2. Final backup of production Mongo.
3. Point the Rust build at production `MONGO_DB` and the production token.
4. Switch the Render service to build `cricverse-lite/` (Dockerfile, multi-stage,
   release profile with LTO and strip). Keep the Python service config in git for
   instant rollback.
5. Watch memory for a week; then drop to the smallest Render instance that holds it.

## 7. Calls left to the builder
- Exact grouping of commands into slash groups, and which aliases are needed.
- Exact cache sizes (emoji, careers, fonts) and trim interval.
- Text layout crate choice (`ab_glyph` vs `cosmic-text`) after a render spike.
- Statistical tolerances for sim parity (propose, then owner signs off).
- Splitting of large Python modules (`league/tournament_manager.py`, 4,897 lines) into
  map rows at symbol level.
- Whether Sentry is worth its RAM given the cost goal (default: off).
