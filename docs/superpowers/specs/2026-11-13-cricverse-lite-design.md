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

### A0. Memory quick wins (one small PR)
- Dashboard env var `MALLOC_ARENA_MAX=2` (owner sets it once in Render's dashboard).
  Fallback in code: at the very top of `bot.py`, before any threads start, call
  `mallopt(M_ARENA_MAX=-8, 2)` through `ctypes` on Linux only, and a periodic
  `malloc_trim(0)` task (every few minutes, Linux only). Reason: 44 `asyncio.to_thread`
  call sites plus Pillow buffers fragment glibc arenas, so RSS climbs and never shrinks.
- discord.py: `max_messages=None`; `member_cache_flags` reduced to what the 2 member
  lookups need; `chunk_guilds_at_startup=False`. (Members intent is not enabled in
  code today, so member cache is already small.)
- Replace Flask keep-alive (`core/keep_alive.py`, separate thread + Flask) with a tiny
  `aiohttp.web` server on the bot's own event loop (aiohttp already ships with
  discord.py). Drops Flask from `requirements.txt`.
- Fonts: cache `ImageFont.truetype` per (path, size) with `functools.lru_cache`
  instead of reloading on every render (e.g. `bot.py:1837`, `bot.py:2561`, `bot.py:3143`).
- `_fetch_emoji_img` (`bot.py:2482`): bounded LRU cache of resized emoji images, and
  async fetch via aiohttp instead of blocking `requests`. Drop `requests` once unused
  (5 call sites).
- Close/`with` images opened by `Image.open`; free large intermediates after encoding.
- Careers: stop loading the whole `careers` collection at boot
  (`career/career_manager.py:210`); load on demand into a bounded LRU cache.
  `all_careers()` callers move to Mongo-side queries/projections where they only need
  a few fields (leaderboards).
- A `cv memstats` owner command that reports RSS and cache sizes, so the owner can see
  the effect without a shell.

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
GitHub Actions on every push and PR: install requirements, run the 7 suites with
`CRICVERSE_STATS_LOCAL_ONLY=1` and no `MONGO_URI`. Later also `cargo fmt --check`,
`cargo clippy`, `cargo test` for `cricverse-lite/`, and the drift check (6.5).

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
