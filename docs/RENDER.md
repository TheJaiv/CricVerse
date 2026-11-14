# Running CricVerse on Render

CricVerse runs as one Render service that deploys from GitHub: every push to `main`
builds and restarts the bot. There is no shell on the server, so everything below is
done from the Render dashboard or from Discord.

The start command is `python bot.py`. `bot.py` is a short entry point; the bot's code
is in the `cricverse/` package (see `cricverse/README.md`).

## Environment variables

Set these in the service's **Environment** tab. Secrets never go in the repo.

| Key | Value | Notes |
| --- | --- | --- |
| `DISCORD_TOKEN` | bot token | required |
| `MONGO_URI` | Atlas connection string | required |
| `MONGO_DB` | `cricket_bot` | default if unset |
| `ADMIN_DISCORD_ID` | owner's Discord user ID | |
| `LOG_CHANNEL_ID` | channel for bot logs | optional |
| `CAREER_MODE`, `CAREER_PUBLIC`, `CAREER_GUI`, `CAREER_GUI_EDIT_INTERVAL` | see `.env.example` | |
| `MALLOC_ARENA_MAX` | `2` | **new**, see below |
| `CRICVERSE_RENDER_WORKERS` | leave unset (2) | optional, see below |
| `CRICVERSE_HOME_GUILD_ID` | your own server's ID | optional, see below |

`PORT` is set by Render itself. When it is present the bot opens a tiny HTTP endpoint
on it (any GET or HEAD returns `Cricket Bot is alive and running!`), which is what
Render's health check and any uptime monitor should hit.

### `MALLOC_ARENA_MAX=2`

Python on Linux uses glibc's memory allocator, which gives each thread its own memory
pool and rarely gives freed memory back. The bot renders images on worker threads, so
without a cap its memory climbs over the day and never comes down.

The bot already applies this cap itself as its very first action and returns freed
memory to the system every 5 minutes. Setting the variable in the dashboard as well
makes sure the cap is in place even before Python starts. Adding it causes one
redeploy; nothing else changes.

### `CRICVERSE_RENDER_WORKERS`

Every image (scorecards, tables, career and live cards) is drawn on a small pool of
worker threads, so a render never freezes the bot. At most this many images are drawn
at once; the rest wait their turn. Each render holds a few full-size images in
memory, so the default of 2 also keeps memory spikes small. Raise it only if images
are slow to arrive during busy tournament days and the instance has memory to spare.

### `CRICVERSE_HOME_GUILD_ID`

The everyday commands have slash versions everywhere (`/career profile`, `/team list`,
`/game over`, ...). The owner tools (`/owner memstats`, `/owner sync`, ...) are only
registered in this one server, so other servers never see them. Each tool still
checks that the caller is an owner. Leave it unset to keep the owner tools prefix-only.

Slash command lists are uploaded to Discord at boot only when they changed. After a
deploy that changes commands, Discord can take a minute to show them; `cv sync`
forces an upload.

## Checking memory from Discord

The owner can run:

- `cv memstats` — current memory (RSS), peak memory since the last restart, thread
  count, guilds, and the size of each in-memory cache.
- `cv memstats trim` — the same, after handing freed memory back to the system first.

How to judge a change:

1. Right after a deploy, run `cv memstats` and note **RSS now**.
2. After a busy day (several matches and tournament images), run it again.
3. Run `cv memstats trim`. If RSS drops a lot after the trim, memory was being held
   but not used, and the 5-minute trim loop will keep it down. If RSS stays high
   after the trim, something is really holding memory: look at which cache line has
   grown.
4. Compare with Render's **Metrics** tab, which shows the same memory over time.

Once RSS stays well under the instance's limit for a week, consider moving to a
smaller instance type.

## Tests and CI

Every push to `main`, and every pull request, runs all of the bot's test suites (the
`tools/*_test.py` files) on GitHub's machines; pushes to other branches run them once
they are opened as a pull request. The result shows on the commit as a green tick or
a red cross, and in full under the repository's **Actions** tab, where you can also
start a run by hand.

- A red cross does not stop Render from deploying that commit. Either look for the
  green tick before relying on a push, or, if your Render dashboard offers it, set
  the service's Auto-Deploy option (Settings, Build & Deploy) to wait for checks to
  pass.
- A run takes about ten minutes. Pushing again to the same branch cancels the older
  run, and pushes that only change Markdown files, `docs/` or `graphify-out/` are
  skipped, so Actions minutes are not wasted.
- The tests never touch the real database or Discord: they run with `MONGO_URI` and
  `DISCORD_TOKEN` blanked out and stats kept local.
- CI uses Python 3.11, the oldest version the bot supports.

To run exactly the same thing on your own computer:

```
python3 tools/run_tests.py               # every suite
python3 tools/run_tests.py career_flow   # just one
```

It prints one PASS or FAIL line per suite, then the last 40 lines of anything that
failed. A suite that runs longer than 15 minutes is stopped and counted as failed.
