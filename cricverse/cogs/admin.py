"""Owner and server settings: sync, memory, player database, tiers, channels."""
from core import memory as _mem
from core.fonts import font_cache_entries
from core import errors as _errors
from core import backup as _backup
import logging
import discord
from discord.ext import commands
import re
import csv
import difflib
import asyncio
import threading
import io
import os
import json
from league.tournament_manager import _LOGO_BYTES
from core.subscription_manager import (
    load_data_from_bin, load_tournament_data_from_bin, save_data_to_bin,
    save_tournament_data_to_bin, update_user_tier, update_server_tier, get_auth_admins,
    toggle_auth_admin, bulk_grant_tier, list_expiring_subs, list_all_subs, remove_subs_by_indexes,
    get_all_players, add_player, update_player, delete_players, clean_duplicate_players,
    toggle_restricted_channel, toggle_ratings_channel, get_match_log_channel,
    set_match_log_channel, clear_match_log_channel, DB_CACHE, get_player_update_channel,
    set_player_update_channel, clear_player_update_channel, set_server_override,
    reset_server_override, get_server_overrides,
)
from core.owners import OWNER_IDS
from cricverse.access import CM, _CAREER_OK
from cricverse.state import active_games, active_test_matches
from cricverse.render.emoji import _EMOJI_IMG_CACHE
from cricverse.admin_db import (
    broadcast_player_update, build_player_added_embed, build_player_update_embed, log_db_update,
    player_update_details,
)
from cricverse.owner import CSVSyncConfirmView, CustomHelpCommand
from cricverse.csv_import import _parse_players_csv
from cricverse.cogs.base import PrefixCogBase

_log = logging.getLogger("cricverse.commands")


class AdminCog(PrefixCogBase):
    def __init__(self, bot):
        self.bot = bot
        self.bot.help_command = CustomHelpCommand()
        self.bot.help_command.cog = self

    @commands.Cog.listener()
    async def on_command_error(self, ctx, error):
        if isinstance(error, commands.CommandNotFound):
            return

        orig = getattr(error, "original", error)

        # If we're already being rate-limited / globally banned, don't try to
        # reply: the send just 429s again and raises, piling more failed
        # requests onto the ban that caused this. Log and bail.
        if isinstance(orig, discord.HTTPException) and orig.status == 429:
            print(f"Rate limited (429) in command '{ctx.command}'; suppressing error reply.")
            return

        # Best-effort reply. The error handler must never raise from its own
        # send, or discord.py logs a second "Ignoring exception" cascade.
        async def _safe_send(content, **kw):
            try:
                await ctx.send(content, **kw)
            except discord.HTTPException as e:
                print(f"on_command_error could not send reply: {e!r}")

        if isinstance(error, (commands.MissingRequiredArgument, commands.BadArgument, commands.TooManyArguments)):
            usage = ctx.command.help.split("Usage: ")[1] if ctx.command.help and "Usage: " in ctx.command.help else f"{ctx.command.name} [arguments...]"
            await _safe_send(f"❌ **Invalid Usage!** {ctx.author.mention}, the correct format is:\n`{ctx.prefix}{usage}`")
        else:
            _log.error("command %s failed: %r", ctx.command, orig,
                       exc_info=(type(orig), orig, orig.__traceback__))
            _errors.report(orig, command=str(ctx.command),
                           slash=ctx.interaction is not None,
                           guild=getattr(ctx.guild, "id", None))
            # Surface the real error to the owner/admins to speed up debugging.
            try:
                _is_admin = (ctx.author.id in OWNER_IDS
                             or (ctx.guild and ctx.author.guild_permissions.administrator)
                             or str(ctx.author.id) in get_auth_admins())
            except Exception:
                _is_admin = False
            if _is_admin:
                await _safe_send(f"⚠️ `{type(orig).__name__}`: {str(orig)[:1800]}")
            else:
                await _safe_send("An unexpected error occurred while running that command.")

    @commands.command(name="force_sync", aliases=["fs"], help="[OWNER] Manually force backup memory cache to Cloud DB.\nUsage: force_sync")
    async def force_sync(self, ctx):
        if ctx.author.id not in OWNER_IDS:
            return await ctx.send("❌ Owner only.")
        try:
            res = await asyncio.to_thread(save_data_to_bin)
            res_t = await asyncio.to_thread(save_tournament_data_to_bin)
            lines = []
            if res is None:
                lines.append("❌ Main DB skipped — MONGO_URI missing.")
            elif res:
                lines.append("✅ Main DB synced to MongoDB.")
            else:
                lines.append("❌ Main DB save failed — check bot logs.")
            if res_t is None:
                lines.append("❌ Tournament DB skipped — MONGO_URI missing.")
            elif res_t:
                lines.append("✅ Tournament DB synced to MongoDB.")
            else:
                lines.append("❌ Tournament DB save failed — check bot logs.")
            await ctx.send("\n".join(lines))
        except Exception as e:
            await ctx.send(f"❌ Error during sync: {e}")

    @commands.command(name="sync", aliases=["synccmds", "force_sync_commands"],
                      help="[OWNER] Force a global slash-command sync. Normally automatic: the bot only syncs when the command list actually changed, because a sync on every restart is heavily rate-limited.\nUsage: sync")
    async def sync_commands(self, ctx):
        if ctx.author.id not in OWNER_IDS:
            return await ctx.send("❌ Owner only.")
        async with ctx.typing():
            try:
                status = await self.bot._sync_commands_if_changed(force=True)
            except Exception as e:
                return await ctx.send(f"❌ Sync failed: `{e}`")
        await ctx.send(f"✅ Slash commands {status}. (Global syncs can take a few minutes to appear.)")

    @commands.command(name="backup",
                      help="[OWNER] Export the database now and send the files (also runs weekly). `backup status` shows the last run.\nUsage: backup [status]")
    async def backup(self, ctx, action: str = ""):
        if ctx.author.id not in OWNER_IDS:
            return await ctx.send("❌ Owner only.")
        if not _backup.mongo_configured():
            return await ctx.send("❌ MONGO_URI is not set; there is nothing to back up.")
        if action.lower() == "status":
            from core.subscription_manager import _get_db
            db = await asyncio.to_thread(_get_db)
            st = await asyncio.to_thread(_backup.read_state, db)
            every = _backup.interval_days()
            return await ctx.send(
                f"🗄️ Last good backup: **{st.get('last_ok') or 'never'}**\n"
                f"Last attempt: {st.get('last_try') or 'never'}\n"
                f"Result: {st.get('last_summary') or '-'}\n"
                f"Schedule: {'every %g days' % every if every > 0 else 'off (CRICVERSE_BACKUP_DAYS=0)'}")
        await ctx.send("🗄️ Backing up the database… the files arrive in the backup channel or your DMs.")
        try:
            summary = await _backup.backup_to_discord(self.bot, "manual")
        except Exception as e:
            _log.error("manual backup failed: %r", e, exc_info=True)
            _errors.report(e, command="backup")
            return await ctx.send(f"❌ Backup failed: {e}")
        await ctx.send(f"✅ {summary}")

    @commands.command(name="memstats", aliases=["mem"],
                      help="[OWNER] Memory use and cache sizes. `memstats trim` hands freed memory back to the OS first.\nUsage: memstats [trim]")
    async def memstats(self, ctx, action: str = ""):
        if ctx.author.id not in OWNER_IDS:
            return await ctx.send("❌ Owner only.")
        trimmed = ""
        if action.lower() == "trim":
            trimmed = " (after trim)" if await asyncio.to_thread(_mem.trim) else " (trim: Linux only)"

        def mb(v):
            return f"{v:.1f} MB" if v is not None else "n/a (not Linux)"

        logos = list(_LOGO_BYTES.values())
        careers = len(getattr(CM, "CAREER_CACHE", {})) if _CAREER_OK else "career mode off"
        rows = [
            ("RSS now" + trimmed, mb(_mem.rss_mb())),
            ("Peak RSS", mb(_mem.peak_rss_mb())),
            ("Threads", threading.active_count()),
            ("Guilds", len(self.bot.guilds)),
            ("Shards", getattr(self.bot, "shard_count", None) or 1),
            ("Cached messages", len(self.bot.cached_messages)),
            ("Careers cached", careers),
            ("Logo URL cache", f"{len(logos)} files, {sum(map(len, logos)) / 1048576:.1f} MB"),
            ("Emoji image cache", f"{len(_EMOJI_IMG_CACHE)} images, {_EMOJI_IMG_CACHE.nbytes / 1048576:.1f} MB"),
            ("Fonts cached", font_cache_entries()),
            ("Active matches", len(active_games) + len(active_test_matches)),
        ]
        await ctx.send(_mem.format_report(rows))

    @commands.command(name="force_load", aliases=["fl"], help="[OWNER] Reload in-memory cache from MongoDB.\nUsage: force_load")
    async def force_load(self, ctx):
        if ctx.author.id not in OWNER_IDS:
            return await ctx.send("❌ Owner only.")
        try:
            await asyncio.to_thread(load_data_from_bin)
            await asyncio.to_thread(load_tournament_data_from_bin)
            await ctx.send(
                f"✅ Cache reloaded from MongoDB — {len(DB_CACHE['players'])} players, "
                f"{len(DB_CACHE['tournaments'])} tournament(s)."
            )
        except Exception as e:
            await ctx.send(f"❌ Error during reload: {e}")

    @commands.command(name="addplayer", aliases=["ap"], help="[ADMIN] Add player to DB.\nUsage: addplayer \"<name>\" <bat> <bowl> <role> <archetype>")
    async def addplayer(self, ctx, name: str, bat: int, bowl: int, role: str, archetype: str):
        admins = get_auth_admins()
        if ctx.author.id not in OWNER_IDS and str(ctx.author.id) not in admins:
            return await ctx.send("❌ Access Denied: Admin only.")
        valid_roles = ["Batter", "Batter_WK", "Bowler_Pace", "Bowler_Spin_Off", "Bowler_Spin_Leg", "All-Rounder_Pace", "All-Rounder_Spin_Off", "All-Rounder_Spin_Leg"]
        valid_archs = ["Aggressor", "Anchor", "Finisher", "Standard", "Vaibhav"]
        if not (0 <= bat <= 100 and 0 <= bowl <= 100):
            return await ctx.send("❌ Bat/Bowl ratings must be 0-100.")
        if role not in valid_roles:
            return await ctx.send(f"❌ Invalid role. Choose from: {', '.join(valid_roles)}")
        if archetype not in valid_archs:
            return await ctx.send(f"❌ Invalid archetype. Choose from: {', '.join(valid_archs)}")
        new_player = {"name": name.strip(), "bat": bat, "bowl": bowl, "role": role, "archetype": archetype}
        success = add_player(new_player)
        if not success:
            return await ctx.send(f"❌ `{name}` already exists in the database!")
        await ctx.send(f"✅ Added `{name}` to the database!")
        await log_db_update("Player Added", name, ctx.author, f"Bat: {bat} | Bowl: {bowl}\nRole: {role}\nArchetype: {archetype}")
        await broadcast_player_update(build_player_added_embed(new_player))

    @commands.command(name="updateplayer", aliases=["up"], help="[ADMIN] Update player in DB.\nUsage: updateplayer \"<name>\" <bat> <bowl> <role> <archetype> [\"<newname>\"]")
    async def updateplayer(self, ctx, name: str, bat: int, bowl: int, role: str, archetype: str, *, new_name: str = None):
        admins = get_auth_admins()
        if ctx.author.id not in OWNER_IDS and str(ctx.author.id) not in admins:
            return await ctx.send("❌ Access Denied: Admin only.")
        valid_roles = ["Batter", "Batter_WK", "Bowler_Pace", "Bowler_Spin_Off", "Bowler_Spin_Leg", "All-Rounder_Pace", "All-Rounder_Spin_Off", "All-Rounder_Spin_Leg"]
        valid_archs = ["Aggressor", "Anchor", "Finisher", "Standard", "Vaibhav"]
        all_p = get_all_players()
        cur = next((p for p in all_p if p["name"].lower() == name.strip().lower()), None)
        if not cur:
            return await ctx.send(f"❌ `{name}` not found in the database.")
        if not (0 <= bat <= 100 and 0 <= bowl <= 100):
            return await ctx.send("❌ Bat/Bowl ratings must be 0-100.")
        if role not in valid_roles:
            return await ctx.send(f"❌ Invalid role. Choose from: {', '.join(valid_roles)}")
        if archetype not in valid_archs:
            return await ctx.send(f"❌ Invalid archetype. Choose from: {', '.join(valid_archs)}")
        final_name = new_name.strip() if new_name else cur["name"]
        if final_name.lower() != cur["name"].lower() and any(p["name"].lower() == final_name.lower() for p in all_p):
            return await ctx.send(f"❌ A player named `{final_name}` already exists!")
        before = dict(cur)
        after = {"name": final_name, "bat": bat, "bowl": bowl, "role": role, "archetype": archetype}
        update_player(cur["name"], after)
        await ctx.send(f"✅ Updated `{final_name}` in the database!")
        await log_db_update("Player Updated", final_name, ctx.author, player_update_details(before, after))
        await broadcast_player_update(build_player_update_embed(before, after))

    # Per-server rating overrides (OWNER-only, separate from the global player DB)
    @commands.command(name="srating", aliases=["serverrating", "soverride"], help="[OWNER] Override a player's ratings for THIS server only (global DB untouched).\nUsage: srating \"<player>\" bat=86 bowl=20 [role=Batter] [arch=Anchor]   ·   srating \"<player>\" reset")
    async def srating(self, ctx, player: str, *args):
        if ctx.author.id not in OWNER_IDS:
            return await ctx.send("❌ Owner only.")
        if not ctx.guild:
            return await ctx.send("❌ Use this inside a server.")
        sid = str(ctx.guild.id)
        all_p = get_all_players()
        cur = next((p for p in all_p if p["name"].lower() == player.strip().lower()), None)
        if not cur:
            close = difflib.get_close_matches(player, [p["name"] for p in all_p], n=1, cutoff=0.6)
            cur = next((p for p in all_p if p["name"] == close[0]), None) if close else None
        if not cur:
            return await ctx.send(f"❌ Player '{player}' not found in the global database.")
        name = cur["name"]

        if len(args) == 1 and args[0].lower() in ("reset", "clear", "remove", "default"):
            if reset_server_override(sid, name):
                return await ctx.send(f"✅ Removed the override for **{name}** on this server — back to global (bat {cur['bat']} · bowl {cur['bowl']}).")
            return await ctx.send(f"ℹ️ **{name}** has no override on this server.")

        valid_roles = ["Batter", "Batter_WK", "Bowler_Pace", "Bowler_Spin_Off", "Bowler_Spin_Leg", "All-Rounder_Pace", "All-Rounder_Spin_Off", "All-Rounder_Spin_Leg"]
        valid_archs = ["Aggressor", "Anchor", "Finisher", "Standard", "Vaibhav"]
        fields = {}
        for a in args:
            if "=" not in a:
                continue
            k, v = a.split("=", 1); k = k.strip().lower(); v = v.strip()
            if k in ("bat", "bowl"):
                if not v.isdigit() or not (0 <= int(v) <= 99):
                    return await ctx.send(f"❌ `{k}` must be a whole number 0-99.")
                fields[k] = int(v)
            elif k == "role":
                if v not in valid_roles:
                    return await ctx.send(f"❌ Invalid role. Choose from: {', '.join(valid_roles)}")
                fields["role"] = v
            elif k in ("arch", "archetype"):
                if v not in valid_archs:
                    return await ctx.send(f"❌ Invalid archetype. Choose from: {', '.join(valid_archs)}")
                fields["archetype"] = v
        if not fields:
            return await ctx.send("❌ Nothing to set. Try `srating \"Virat Kohli\" bat=96 bowl=50`  or  `srating \"Virat Kohli\" reset`.")
        set_server_override(sid, name, fields)
        eff = {**cur, **get_server_overrides(sid).get(name.lower(), {})}
        await ctx.send(
            f"✅ **{name}** overridden on **this server only**:\n"
            f"🏏 bat **{eff['bat']}** · 🎯 bowl **{eff['bowl']}** · {eff['role']} · {eff['archetype']}\n"
            f"-# Global DB unchanged (bat {cur['bat']} · bowl {cur['bowl']}). Applies to all matches on this server."
        )

    @commands.command(name="sratings", aliases=["serverratings", "soverrides"], help="[OWNER] List this server's player rating overrides.\nUsage: sratings")
    async def sratings(self, ctx):
        if ctx.author.id not in OWNER_IDS:
            return await ctx.send("❌ Owner only.")
        if not ctx.guild:
            return await ctx.send("❌ Use this inside a server.")
        srv = get_server_overrides(str(ctx.guild.id))
        if not srv:
            return await ctx.send("ℹ️ No rating overrides on this server. Set one with `srating \"<player>\" bat=.. bowl=..`.")
        base = {p["name"].lower(): p for p in get_all_players()}
        lines = []
        for key, o in sorted(srv.items()):
            g = base.get(key, {})
            nm = o.get("name", key)
            parts = []
            for f, lbl in (("bat", "bat"), ("bowl", "bowl"), ("role", "role"), ("archetype", "arch")):
                if f in o:
                    gv = g.get(f, "?")
                    parts.append(f"{lbl} {gv}→**{o[f]}**" if gv != o[f] else f"{lbl} **{o[f]}**")
            lines.append(f"• **{nm}** — {' · '.join(parts)}")
        embed = discord.Embed(title=f"🎚️ Server Rating Overrides — {ctx.guild.name}", description="\n".join(lines), color=discord.Color.teal())
        embed.set_footer(text="Owner-only · applies to all matches on THIS server · global DB unchanged")
        await ctx.send(embed=embed)

    @commands.command(name="deleteplayer", aliases=["dp"], help="[ADMIN] Delete a player from DB.\nUsage: deleteplayer \"<name>\"")
    async def deleteplayer(self, ctx, *, name: str):
        admins = get_auth_admins()
        if ctx.author.id not in OWNER_IDS and str(ctx.author.id) not in admins:
            return await ctx.send("❌ Access Denied: Admin only.")
        all_p = get_all_players()
        found = [p["name"] for p in all_p if p["name"].lower().strip() == name.lower().strip()]
        if not found:
            return await ctx.send(f"❌ Could not find `{name}` in the database.")
        delete_players(found)
        await ctx.send(f"✅ Deleted `{', '.join(found)}` from the database.")
        await log_db_update("Player Deleted", name, ctx.author, f"Removed: {', '.join(found)}")

    @commands.command(name="cleanduplicates", aliases=["cd"], help="[ADMIN] Remove duplicate players from DB.\nUsage: cleanduplicates")
    async def cleanduplicates(self, ctx):
        admins = get_auth_admins()
        if ctx.author.id not in OWNER_IDS and str(ctx.author.id) not in admins:
            return await ctx.send("❌ Access Denied: Admin only.")
        removed_names = clean_duplicate_players()
        if removed_names:
            await ctx.send(f"✅ Removed {len(removed_names)} duplicate(s): " + ", ".join(removed_names[:50]))
            await log_db_update("Database Cleaned", "Duplicates Removed", ctx.author, f"Removed {len(removed_names)} duplicates:\n{', '.join(removed_names[:50])}")
        else:
            await ctx.send("✅ No duplicates found. Database is clean.")

    @commands.command(name="dump_cache", aliases=["dc"], help="[OWNER] Export tournament cache as JSON file.\nUsage: dump_cache")
    async def dump_cache(self, ctx):
        if ctx.author.id not in OWNER_IDS:
            return await ctx.send("❌ Owner only.")
        try:
            data = {"tournaments": DB_CACHE.get("tournaments", [])}
            raw = json.dumps(data, indent=2, ensure_ascii=False)
            file = discord.File(fp=io.BytesIO(raw.encode("utf-8")), filename="tournament_cache_dump.json")
            await ctx.send("📦 Current in-memory tournament data:", file=file)
        except Exception as e:
            await ctx.send(f"❌ Dump failed: {e}")

    @commands.command(name="restore_tournament", aliases=["restore_tourney", "rt"], help="[OWNER] Restore tournament(s) from an attached JSON backup.\nUsage: attach the backup JSON + restore_tournament")
    async def restore_tournament(self, ctx):
        if ctx.author.id not in OWNER_IDS:
            return await ctx.send("❌ Owner only.")
        # Find the JSON from: this message, a replied-to message, or recent channel history
        att = None
        if ctx.message.attachments:
            att = ctx.message.attachments[0]
        elif ctx.message.reference and ctx.message.reference.message_id:
            try:
                ref = await ctx.channel.fetch_message(ctx.message.reference.message_id)
                if ref.attachments:
                    att = ref.attachments[0]
            except Exception:
                pass
        if att is None:
            try:
                async for _m in ctx.channel.history(limit=25):
                    _js = [a for a in _m.attachments if a.filename.lower().endswith(".json")]
                    if _js:
                        att = _js[0]; break
            except Exception:
                pass
        if att is None:
            return await ctx.send(
                "❌ No JSON file found. Send it any of these ways:\n"
                "• attach the file **with** `cv restore_tournament` typed as the caption, **or**\n"
                "• upload the file, then **reply** to it with `cv restore_tournament`, **or**\n"
                "• upload the file, then send `cv restore_tournament` right after (I scan the last 25 messages).")
        try:
            raw = await att.read()
            data = json.loads(raw.decode("utf-8"))
        except Exception as e:
            return await ctx.send(f"❌ Could not read/parse `{att.filename}`: {e}")
        # accept {"tournaments":[...]} OR a single tournament object
        if isinstance(data, dict) and "tournaments" in data:
            incoming = data["tournaments"]
        elif isinstance(data, dict) and "server_id" in data and "schedule" in data:
            incoming = [data]
        else:
            return await ctx.send("❌ Not a valid tournament backup (expected a `tournaments` list or a tournament object).")
        if not incoming:
            return await ctx.send("❌ Backup contained no tournaments.")
        try:
            await asyncio.to_thread(load_tournament_data_from_bin)  # pull current state first (don't clobber other servers)
            tours = DB_CACHE.get("tournaments", []) or []
            lines = []
            for td in incoming:
                sid, name = td.get("server_id"), td.get("name")
                tours = [x for x in tours if not (x.get("server_id") == sid and x.get("name") == name)]
                tours.append(td)
                done = sum(1 for m in td.get("schedule", []) if m.get("status") == "completed")
                lines.append(f"• **{name}** (server `{sid}`) — {done}/{len(td.get('schedule', []))} matches")
            DB_CACHE["tournaments"] = tours
            ok = await asyncio.to_thread(save_tournament_data_to_bin)
            if not ok:
                return await ctx.send("❌ Wrote to memory but **MongoDB save failed** — check MONGO_URI / logs.")
            await ctx.send("✅ Restored & saved to MongoDB (also live in memory now):\n" + "\n".join(lines) +
                           "\n\nCheck with your tournament status command. `cv force_load` re-reads from Mongo to double-confirm.")
        except Exception as e:
            await ctx.send(f"❌ Restore failed: {e}")

    @commands.command(name="sync_csv", aliases=["scsv"], help="[OWNER] Sync players from players_master.csv to DB.\nShows the new players first — toggle off any you don't want, then confirm.\nUsage: sync_csv")
    async def sync_csv(self, ctx):
        if ctx.author.id not in OWNER_IDS:
            return await ctx.send("❌ Owner only.")
        if not os.path.exists("data/players_master.csv"):
            return await ctx.send("❌ `data/players_master.csv` not found.")
        try:
            existing = {p["name"].lower() for p in get_all_players()}
            new_players, seen = [], set()
            with open("data/players_master.csv", "r", encoding="utf-8-sig") as f:
                reader = csv.DictReader(f)
                for row in reader:
                    name = row["Name"].strip()
                    key = name.lower()
                    if key in existing or key in seen:
                        continue
                    seen.add(key)
                    new_players.append({
                        "name": name,
                        "bat": int(row["Bat"]),
                        "bowl": int(row["Bowl"]),
                        "role": row["Role"].strip(),
                        "archetype": row["Archetype"].strip()
                    })
            if not new_players:
                return await ctx.send("✅ Sync complete! No new players found (database already up to date).")
            view = CSVSyncConfirmView(ctx, new_players)
            view.message = await ctx.send(embed=view.build_embed(), view=view)
        except Exception as e:
            await ctx.send(f"❌ Error during sync: {e}")

    @commands.command(name="importplayers", aliases=["ipcsv", "bulkaddplayers", "bap"],
                      help="[ADMIN] Bulk-add players from CSV data you paste or attach.\n"
                           "Header row: Name,Bat,Bowl,Role,Archetype (column order doesn't matter).\n"
                           "Usage: importplayers <paste CSV, ideally in a ```csv fenced block>\n"
                           "  or: attach a .csv file with the command\n"
                           "  or: reply to a message/file containing the CSV data with `importplayers`\n"
                           "Example row: Virat Kohli,92,15,Batter,Anchor")
    async def importplayers(self, ctx, *, data: str = ""):
        admins = get_auth_admins()
        if ctx.author.id not in OWNER_IDS and str(ctx.author.id) not in admins:
            return await ctx.send("❌ Access Denied: Admin only.")

        raw = None
        if ctx.message.attachments:
            try:
                raw = (await ctx.message.attachments[0].read()).decode("utf-8-sig")
            except Exception as e:
                return await ctx.send(f"❌ Could not read attachment: {e}")
        elif ctx.message.reference and ctx.message.reference.message_id:
            try:
                ref = await ctx.channel.fetch_message(ctx.message.reference.message_id)
                if ref.attachments:
                    raw = (await ref.attachments[0].read()).decode("utf-8-sig")
                elif ref.content:
                    raw = ref.content
            except Exception:
                pass
        if raw is None and data.strip():
            raw = data.strip()
        if raw is None:
            return await ctx.send(
                "❌ No CSV data found. Attach a `.csv` file, reply to a message/file containing it, "
                "or paste it after the command (a ```csv fenced block works best).\n"
                "Header row: `Name,Bat,Bowl,Role,Archetype` · Example: `Virat Kohli,92,15,Batter,Anchor`"
            )
        m = re.search(r"```(?:csv)?\s*\n?(.*?)```", raw, re.DOTALL)
        if m:
            raw = m.group(1)

        valid, errors = _parse_players_csv(raw)

        existing = {p["name"].lower() for p in get_all_players()}
        already_have = [p["name"] for p in valid if p["name"].lower() in existing]
        new_players = [p for p in valid if p["name"].lower() not in existing]

        if errors:
            err_text = "\n".join(errors)
            if len(err_text) > 1500:
                await ctx.send(f"⚠️ **{len(errors)} row(s) skipped** — details attached:",
                               file=discord.File(io.BytesIO(err_text.encode()), filename="import_errors.txt"))
            else:
                await ctx.send(f"⚠️ **{len(errors)} row(s) skipped:**\n```\n{err_text}\n```")

        if not new_players:
            msg = "❌ No new players to import."
            if already_have:
                msg += f" **{len(already_have)}** already exist in the database."
            return await ctx.send(msg)

        note = f" (**{len(already_have)}** already in DB, skipped)" if already_have else ""
        view = CSVSyncConfirmView(ctx, new_players,
                                  title="📥 Bulk Player Import — Confirm", source="Bulk CSV Import")
        view.message = await ctx.send(content=f"Found **{len(new_players)}** new player(s) to add{note}.",
                                      embed=view.build_embed(), view=view)

    @commands.command(name="set_user_tier", aliases=["sut"], help="[OWNER] Assign subscription tier to a user (optional auto-expiry).\nUsage: set_user_tier @user <tier> [days]\nTiers: Basic, Standard, Single, Server Pro, Career Beta, None\n`days` optional — e.g. `sut @user Standard 30` auto-removes after 30 days.")
    async def set_user_tier(self, ctx, user: discord.Member, *, tier: str):
        if ctx.author.id not in OWNER_IDS:
            return await ctx.send("❌ Owner only.")
        valid = {
            "Basic": "Basic (1 Sim/Day | T20/ODI)",
            "Standard": "Standard (1 Sim/Day | All)",
            "Single": "Single (1 Match Consumable)",
            "Server Pro": "Server Pro (Unlimited on Silver/Diamond)",
            "Career Beta": "Career Beta (Career Mode Access)",
            "None": "None (Remove)"
        }
        # Optional trailing day-count: "Standard 30" -> 30-day auto-expiry.
        days = 0
        tier = tier.strip()
        parts = tier.rsplit(None, 1)
        if len(parts) == 2 and parts[1].isdigit():
            tier, days = parts[0].strip(), int(parts[1])
        if tier not in valid:
            return await ctx.send(f"❌ Invalid tier. Choose from: {', '.join(valid.keys())}")
        msg = update_user_tier(str(user.id), tier, valid[tier], user.mention, days=days)
        await ctx.send(msg)

    @commands.command(name="giveaway_tier", aliases=["gift_tier", "bulk_tier"], help="[OWNER] Grant a tier to MANY users at once, auto-expiring after N days.\nUsage: giveaway_tier <tier> <days> <@user/id> <@user/id> …  (days=0 = permanent)\nPaste any mix of mentions and raw IDs; they auto-remove when the days run out.")
    async def giveaway_tier(self, ctx, tier: str, days: int, *, targets: str = ""):
        if ctx.author.id not in OWNER_IDS:
            return await ctx.send("❌ Owner only.")
        valid = {
            "Basic": "Basic (1 Sim/Day | T20/ODI)",
            "Standard": "Standard (1 Sim/Day | All)",
            "Single": "Single (1 Match Consumable)",
            "Server Pro": "Server Pro (Unlimited on Silver/Diamond)",
            "Career Beta": "Career Beta (Career Mode Access)",
        }
        tier = tier.strip()
        if tier not in valid:
            return await ctx.send(f"❌ Invalid tier. Choose from: {', '.join(valid)} *(cannot bulk-remove; use `None` via set_user_tier)*")
        # Collect user IDs from mentions AND raw numeric IDs pasted in the message.
        ids = {str(m.id) for m in ctx.message.mentions}
        ids |= set(re.findall(r'\b(\d{15,20})\b', targets))
        if not ids:
            return await ctx.send("❌ No users found. Paste mentions and/or raw user IDs after the tier & days.\n"
                                  "Example: `cv giveaway_tier Standard 30 @a @b 123456789012345678`")
        count, expires = bulk_grant_tier(ids, tier, days)
        if expires:
            await ctx.send(f"🎁 Granted **{valid[tier]}** to **{count}** user(s) — auto-expires on **{expires}** "
                           f"({days} days). No cleanup needed; they'll be removed automatically.\n"
                           f"-# Check anytime with `cv expiring_tiers`.")
        else:
            await ctx.send(f"🎁 Granted **{valid[tier]}** to **{count}** user(s) — **permanent** (no expiry).")

    @commands.command(name="expiring_tiers", aliases=["giveaway_list", "timed_tiers"], help="[OWNER] List every timed subscription and when it expires.\nUsage: expiring_tiers")
    async def expiring_tiers(self, ctx):
        if ctx.author.id not in OWNER_IDS:
            return await ctx.send("❌ Owner only.")
        rows = list_expiring_subs()
        if not rows:
            return await ctx.send("📭 No timed subscriptions active.")
        from datetime import date
        lines = []
        for kind, ident, tier, exp in rows[:40]:
            left = (date.fromisoformat(exp) - date.today()).days
            who = f"<@{ident}>" if kind == "user" else f"Server `{ident}`"
            lines.append(f"• {who} — **{tier}** · expires **{exp}** ({left}d left)")
        e = discord.Embed(title=f"⏳ Timed Subscriptions ({len(rows)})",
                          description="\n".join(lines), color=discord.Color.blurple())
        if len(rows) > 40:
            e.set_footer(text=f"showing 40 of {len(rows)} · expired ones auto-remove on next use")
        await ctx.send(embed=e)

    @commands.command(name="list_subs", aliases=["subs", "all_subs"], help="[OWNER] List EVERY active subscription (users + servers) with index numbers.\nUsage: list_subs\nRemove one with `cv remove_sub <index>`.")
    async def list_subs(self, ctx):
        if ctx.author.id not in OWNER_IDS:
            return await ctx.send("❌ Owner only.")
        rows = list_all_subs()
        if not rows:
            return await ctx.send("📭 No active subscriptions.")
        user_lines, server_lines = [], []
        for i, (kind, ident, tier, exp) in enumerate(rows, 1):
            tail = f" · expires **{exp}**" if exp else ""
            if kind == "user":
                user_lines.append(f"`{i:>2}.` <@{ident}> — **{tier}**{tail}")
            else:
                g = self.bot.get_guild(int(ident)) if ident.isdigit() else None
                who = f"**{g.name}** (`{ident}`)" if g else f"Server `{ident}`"
                server_lines.append(f"`{i:>2}.` {who} — **{tier}**{tail}")
        e = discord.Embed(title=f"📋 Active Subscriptions ({len(rows)})",
                          color=discord.Color.blurple())
        # Embed fields cap at 1024 chars - chunk each section into as many fields as needed.
        for label, lines in (("👤 Users", user_lines), ("🏠 Servers", server_lines)):
            if not lines:
                continue
            chunk, first = [], True
            for ln in lines:
                if sum(len(c) + 1 for c in chunk) + len(ln) > 1000:
                    e.add_field(name=label if first else f"{label} (cont.)",
                                value="\n".join(chunk), inline=False)
                    chunk, first = [], False
                chunk.append(ln)
            e.add_field(name=label if first else f"{label} (cont.)",
                        value="\n".join(chunk), inline=False)
        e.set_footer(text="Remove with: cv remove_sub <index>")
        await ctx.send(embed=e)

    @commands.command(name="remove_sub", aliases=["rsub", "del_sub"], help="[OWNER] Remove subscription(s) by index from `list_subs`.\nUsage: remove_sub <index> [index …]\nAll indexes are read from the SAME `cv subs` list — e.g. `cv rsub 1 3 5` removes rows 1, 3 and 5 as shown.")
    async def remove_sub(self, ctx, *indexes: int):
        if ctx.author.id not in OWNER_IDS:
            return await ctx.send("❌ Owner only.")
        if not indexes:
            return await ctx.send("❌ Give at least one index — e.g. `cv rsub 2` or `cv rsub 1 3 5`. Run `cv subs` to see them.")
        removed, invalid = remove_subs_by_indexes(indexes)
        lines = []
        for kind, ident, tier, exp in removed:
            if kind == "user":
                who = f"<@{ident}>"
            else:
                g = self.bot.get_guild(int(ident)) if ident.isdigit() else None
                who = f"**{g.name}** (`{ident}`)" if g else f"Server `{ident}`"
            lines.append(f"🗑️ Removed **{tier}** subscription from {who}.")
        msg = "\n".join(lines) if lines else "❌ Nothing removed."
        if invalid:
            msg += f"\n⚠️ No subscription at index(es): {', '.join(map(str, invalid))} — run `cv subs` to check."
        await ctx.send(msg)

    @commands.command(name="set_server_tier", aliases=["sst"], help="[OWNER] Assign subscription tier to a server (optional auto-expiry).\nUsage: set_server_tier <server_id> <tier> [days]\nTiers: Bronze, Silver, Gold, Diamond, None\n`days` optional — e.g. `sst 12345 Gold 30` auto-removes after 30 days.")
    async def set_server_tier(self, ctx, server_id: str, *, tier: str):
        if ctx.author.id not in OWNER_IDS:
            return await ctx.send("❌ Owner only.")
        valid = {
            "Bronze": "Bronze (10 Sims/Day | All)",
            "Silver": "Silver (Unlimited | All)",
            "Gold": "Gold (Tournament Only)",
            "Diamond": "Diamond (Unlimited + Tournament)",
            "None": "None (Remove)"
        }
        days = 0
        tier = tier.strip()
        parts = tier.rsplit(None, 1)
        if len(parts) == 2 and parts[1].isdigit():
            tier, days = parts[0].strip(), int(parts[1])
        if tier not in valid:
            return await ctx.send(f"❌ Invalid tier. Choose from: {', '.join(valid.keys())}")
        msg = update_server_tier(server_id, tier, valid[tier], days=days)
        await ctx.send(msg)

    @commands.command(name="authadmin", aliases=["aa"], help="[OWNER] Toggle admin permissions for a user.\nUsage: authadmin @user")
    async def authadmin(self, ctx, user: discord.Member):
        if ctx.author.id not in OWNER_IDS:
            return await ctx.send("❌ Owner only.")
        added = toggle_auth_admin(str(user.id))
        if added:
            await ctx.send(f"✅ {user.mention} is now an **Admin** and can add/update players.")
        else:
            await ctx.send(f"🚫 Admin permissions **revoked** for {user.mention}.")

    @commands.command(name="toggle_channel_lock", aliases=["tcl"], help="[ADMIN] Lock or unlock matches in this channel.\nUsage: toggle_channel_lock")
    async def toggle_channel_lock(self, ctx):
        is_owner = ctx.author.id in OWNER_IDS
        has_perms = ctx.author.guild_permissions.manage_channels
        if not (is_owner or has_perms):
            return await ctx.send("❌ You need Manage Channels permission.")
        locked = toggle_restricted_channel(str(ctx.channel.id))
        if locked:
            await ctx.send("🔒 **Channel Locked:** Matches can no longer be played in this channel.")
        else:
            await ctx.send("🔓 **Channel Unlocked:** Matches can now be played in this channel.")

    @commands.command(name="toggle_ratings_channel", aliases=["trc"], help="[OWNER] Toggle player ratings visibility in this channel.\nUsage: toggle_ratings_channel")
    async def toggle_ratings_channel_cmd(self, ctx):
        if ctx.author.id not in OWNER_IDS:
            return await ctx.send("❌ Owner only.")
        added = toggle_ratings_channel(str(ctx.channel.id))
        if added:
            await ctx.send("📊 **Ratings Channel Enabled:** Player ratings are now visible to everyone in this channel.")
        else:
            await ctx.send("🔒 **Ratings Channel Disabled:** Player ratings are now hidden in this channel.")

    @commands.command(name="set_log_channel", aliases=["slc"], help="[ADMIN] Set this channel as the match log channel for this server. Run again to disable.\nUsage: set_log_channel")
    async def set_log_channel_cmd(self, ctx):
        if not ctx.author.guild_permissions.administrator and ctx.author.id not in OWNER_IDS:
            return await ctx.send("❌ Server Admins only.")
        if not ctx.guild:
            return await ctx.send("❌ This command must be used in a server.")
        server_id = str(ctx.guild.id)
        existing = get_match_log_channel(server_id)
        if existing and existing == str(ctx.channel.id):
            clear_match_log_channel(server_id)
            await ctx.send("🔕 **Match Log Disabled:** Final scorecards will no longer be logged in this server.")
        else:
            set_match_log_channel(server_id, str(ctx.channel.id))
            await ctx.send(f"📋 **Match Log Enabled:** Final scorecards for all matches on this server will be sent here.")

    @commands.command(name="set_update_channel", aliases=["suc", "playerlog"], help="[ADMIN] Set this channel as the public player-update feed (buffs / nerfs / new players). Run again to disable.\nUsage: set_update_channel")
    async def set_update_channel_cmd(self, ctx):
        if not ctx.author.guild_permissions.administrator and ctx.author.id not in OWNER_IDS:
            return await ctx.send("❌ Server Admins only.")
        if not ctx.guild:
            return await ctx.send("❌ This command must be used in a server.")
        server_id = str(ctx.guild.id)
        existing = get_player_update_channel(server_id)
        if existing and existing == str(ctx.channel.id):
            clear_player_update_channel(server_id)
            await ctx.send("🔕 **Player Updates Disabled:** buffs and nerfs will no longer be posted in this server.")
        else:
            set_player_update_channel(server_id, str(ctx.channel.id))
            await ctx.send("📢 **Player Updates Enabled:** every buff, nerf and new player in the database will be posted here for everyone.\n-# Ratings stay hidden — the feed shows the direction of the change, not the numbers.")
