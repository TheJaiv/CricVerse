"""Background loops, on_ready and interaction tracking."""
from core import memory as _mem
import discord
from discord import app_commands
from discord.ext import tasks
import asyncio
import logging
import time
from core.subscription_manager import database_loaded, flush_saves, reload_from_db
from core import global_stats as gstats
from core import backup as _backup
from core import errors as _errors
from core.owners import ADMIN_DISCORD_ID
from cricverse.state import active_test_matches, bot
from cricverse.guards import (
    MATCH_IDLE_TIMEOUT, MATCH_MAX_LIFETIME, _active_channel_ids, _channel_has_activity,
    _touch_channel, channel_activity, channel_started,
)

_log = logging.getLogger("cricverse.commands")


@bot.tree.error
async def on_slash_error(interaction: discord.Interaction, error: app_commands.AppCommandError):
    """Log a failed slash command and tell the user. Without a reply Discord only shows
    "The application did not respond". Commands bridged from `cv` have their own handler."""
    if isinstance(error, app_commands.CheckFailure):
        text = "❌ You cannot use that command here."
    else:
        orig = getattr(error, "original", error)
        name = getattr(interaction.command, "qualified_name", "?")
        _log.error("slash command /%s failed: %r", name, orig, exc_info=(type(orig), orig, orig.__traceback__))
        _errors.report(orig, command=name, slash=True, guild=interaction.guild_id)
        text = "❌ Something went wrong while running that command. Please try again."
    try:
        if interaction.response.is_done():
            await interaction.followup.send(text, ephemeral=True)
        else:
            await interaction.response.send_message(text, ephemeral=True)
    except discord.HTTPException as e:
        print(f"slash error reply could not be sent: {e!r}")


# ---- Cloud database & security ----
@tasks.loop(hours=1)
async def auto_sync_db():
    """Refresh in-memory cache from MongoDB every hour (picks up manual edits).

    Every loader here is a BLOCKING pymongo call. Run straight on the event loop they
    froze the whole bot for as long as Mongo took to answer - which expired every
    queued Discord interaction (10062 "Unknown interaction") and released a burst of
    backed-up REST calls straight into the rate limiter. This fires hourly regardless
    of traffic, which is why it bit at 6am with nobody playing. Off-thread now."""
    await reload_from_db()

@tasks.loop(hours=6)
async def global_stats_backup():
    """Crash safety net for the SIGTERM backup: if the process dies without a graceful
    shutdown (hard kill / crash), the owner still has a DM'd copy at most 6h old."""
    if not gstats.is_dirty():
        return
    try:
        owner = await bot.fetch_user(ADMIN_DISCORD_ID)
        await owner.send(f"🗃️ Periodic global stats backup — **{gstats.player_count()}** players:",
                         file=discord.File(gstats.flush_to_disk(), filename="global_stats.json"))
        gstats.clear_dirty()
    except Exception as e:
        print(f"Periodic stats backup failed: {e}")

@tasks.loop(hours=1)
async def weekly_db_backup():
    """Weekly export of the whole database to the owner (core/backup.py). Checks
    hourly; the last successful backup time lives in Mongo, so restarts don't
    reset the week. Off when CRICVERSE_BACKUP_DAYS=0 or MONGO_URI is unset."""
    await _backup.maybe_backup(bot)


@weekly_db_backup.before_loop
async def _backup_wait():
    # Let boot (cache loads, command sync) finish before a possible first backup.
    await bot.wait_until_ready()
    await asyncio.sleep(300)


@tasks.loop(minutes=5)
async def memory_trim():
    """Hand freed heap back to the OS (glibc keeps it otherwise). Linux only."""
    try:
        await asyncio.to_thread(_mem.trim)
    except Exception as e:      # an unhandled error would stop the loop for good
        print(f"memory_trim error (ignored): {e}")


@tasks.loop(seconds=60)
async def reap_idle_matches():
    """Safety net: force-cancel any match/setup/draft/test that has gone silent for
    MATCH_IDLE_TIMEOUT so an abandoned activity can't clog its channel forever. Live
    broadcasts touch their channel every over, so only genuinely idle ones get reaped.
    The teardown itself is graceful - a running sim loop sees its active_games entry
    vanish and stops cleanly on its next ball."""
    now = time.monotonic()
    for cid in _active_channel_ids():        # snapshot set - safe to mutate dicts inside
        channel_started.setdefault(cid, now)  # remember when this activity first appeared
        last = channel_activity.get(cid)
        if last is None:
            channel_activity[cid] = now      # first sighting: start its clock, don't reap yet
            continue
        idle = now - last >= MATCH_IDLE_TIMEOUT
        # Hard ceiling catches a runaway that keeps itself "active" forever. Tests run long
        # by design, so they are only ever reaped for idleness, never for age.
        too_old = (cid not in active_test_matches
                   and now - channel_started[cid] >= MATCH_MAX_LIFETIME)
        if not (idle or too_old):
            continue
        if _force_end_channel(cid):
            reason = "ran too long" if too_old else "no recent activity"
            channel = bot.get_channel(cid)
            if channel is not None:
                try:
                    await channel.send(f"⏱️ **Match cancelled** — {reason}. The channel is free again.")
                except discord.HTTPException:
                    pass
    # Forget timestamps for channels that are no longer active (incl. just-reaped ones).
    still_active = _active_channel_ids()
    for cid in [c for c in channel_activity if c not in still_active]:
        channel_activity.pop(cid, None)
    for cid in [c for c in channel_started if c not in still_active]:
        channel_started.pop(cid, None)

async def _stats_shutdown_backup():
    """Render sends SIGTERM ~30s before killing the process (deploy/restart/spin-down).
    The local disk is wiped, so the stats file gets DM'd out while the gateway is
    still connected; the owner re-uploads it with `cv importstats` after the restart."""
    try:
        if gstats.is_dirty() and gstats.player_count():
            owner = await bot.fetch_user(ADMIN_DISCORD_ID)
            await owner.send("⚠️ **Bot is restarting** — restore with `cv importstats` once it's back:",
                             file=discord.File(gstats.flush_to_disk(), filename="global_stats.json"))
            gstats.clear_dirty()
    except Exception as e:
        print(f"Shutdown stats backup failed: {e}")
    finally:
        # Let queued Mongo saves finish before the process goes (core/save_queue.py).
        try:
            if not await asyncio.to_thread(flush_saves, 15.0):
                print("Shutdown: some saves were still running after 15s")
        except Exception as e:
            print(f"Shutdown save flush failed: {e}")
        await bot.close()

@bot.event
async def on_ready():
    print(f"Logged in successfully as {bot.user.name}")
    # Discord sends on_ready again after every reconnect; the cache is current by then.
    for _ in range(3):
        if database_loaded():
            break
        await reload_from_db()
        if not database_loaded():
            await asyncio.sleep(10)
    # Warm the global stats from Mongo HERE. _load() is lazy, and letting it fire
    # for the first time mid-match would put a blocking Mongo read on the event
    # loop (see the 10062 "Unknown interaction" class of bug). At boot it is free.
    try:
        _n = await asyncio.to_thread(gstats.player_count)
        print(f"Global stats ready — {_n} players.")
    except Exception as e:
        print(f"⚠️ global stats load failed (ignored): {e}")
    if not auto_sync_db.is_running():
        auto_sync_db.start()
    if not global_stats_backup.is_running():
        global_stats_backup.start()
    if not reap_idle_matches.is_running():
        reap_idle_matches.start()
    if not memory_trim.is_running():
        memory_trim.start()
    if not weekly_db_backup.is_running():
        weekly_db_backup.start()
    print("Memory Cache Loaded and Ready.")

@bot.listen('on_interaction')
async def _track_interaction_activity(interaction: discord.Interaction):
    """Any button/select click in a live match or setup keeps its channel alive."""
    cid = interaction.channel_id
    if cid is not None and _channel_has_activity(cid):
        _touch_channel(cid)


def _bind_later_names():
    """Called by cricverse/__init__.py once every module has loaded: these
    names are defined in modules later in the load order."""
    global _force_end_channel
    from cricverse.test_match import _force_end_channel
