# Running CricVerse on Render

CricVerse runs as one Render service that deploys from GitHub: every push to `main`
builds and restarts the bot. There is no shell on the server, so everything below is
done from the Render dashboard or from Discord.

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
