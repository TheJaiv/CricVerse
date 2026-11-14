"""Global stats, conditions, match counts, player search and lists."""
import discord
from discord.ext import commands
import difflib
import asyncio
import io
from league.tournament_manager import canonical_pitch, canonical_weather, ALL_PITCHES, ALL_WEATHER
from core.subscription_manager import (
    get_auth_admins, get_all_players, get_match_counts, apply_server_overrides,
    get_server_overrides,
)
from core import global_stats as gstats
from core import conditions_stats as cstats
from core.owners import OWNER_IDS
from cricverse.state import _set_match_count
from cricverse.players import (
    _build_playerlist_csv_txt, _build_playerlist_ratings_txt, _build_playerlist_txt,
    _can_see_ratings, _is_server_pro, send_player_profile,
)
from cricverse.stats_boards import GlobalPlayerCardView, build_gs_board_embed, build_gs_player_embed
from cricverse.conditions import ConditionsView, _conditions_embed
from cricverse.views.global_board import GlobalBoardView
from cricverse.cogs.base import PrefixCogBase


class StatsCog(PrefixCogBase):

    # ---- Global player stats (local json - see core/global_stats.py) ----

    @commands.command(name="globalstats", aliases=["gstats", "gs"],
                      help="Global career stats across every real match (testplayer excluded), split by T20/ODI/Test/Custom.\nUsage: globalstats <player> — or no name for the all-format leaderboards.")
    async def globalstats(self, ctx, *, player_name: str = None):
        if not gstats.player_count():
            return await ctx.send("📭 No global stats recorded yet — finish some matches first!")

        if not player_name:
            # Most Runs by default; the dropdown flips between every other board.
            return await ctx.send(embed=build_gs_board_embed("runs"), view=GlobalBoardView())

        names = gstats.player_names()
        target = next((n for n in names if n.lower() == player_name.lower()), None)
        if not target:
            close = difflib.get_close_matches(player_name, names, n=1, cutoff=0.6)
            if not close:
                return await ctx.send(f"❌ No global stats for **{player_name}** yet.")
            target = close[0]

        p = gstats.player_stats(target)
        first = next((fmt for fmt in gstats.FORMATS if fmt in p), None)
        if not first:
            return await ctx.send(f"❌ No global stats for **{target}** yet.")
        await ctx.send(embed=build_gs_player_embed(target, p, first),
                       view=GlobalPlayerCardView(target, p, first))

    # ---- Pitch x Weather conditions tracker (MongoDB - see core/conditions_stats.py) ----

    @commands.command(name="conditions", aliases=["cond", "pw"],
                      help="What a pitch (and weather) actually plays like across every real match, split by format (buttons switch T20/ODI/Test/Custom): avg innings scores, wickets, chase-win %, and whether pace or spin does the damage.\nUsage: conditions — overview · conditions <pitch> · conditions <pitch> <weather>")
    async def conditions(self, ctx, *, query: str = None):
        # ---- parse "<pitch> [weather...]" (weather can be two words, e.g. Dry Heat) ----
        pitch = weather = None
        if query:
            parts = query.split()
            pitch = canonical_pitch(parts[0])
            if not pitch:
                return await ctx.send(f"❌ Invalid pitch **{parts[0]}**.\nPitches: {', '.join(ALL_PITCHES)}")
            if len(parts) > 1:
                weather = canonical_weather(" ".join(parts[1:]))
                if not weather:
                    return await ctx.send(f"❌ Invalid weather **{' '.join(parts[1:])}**.\nWeather: {', '.join(ALL_WEATHER)}")

        # formats with data for this scope drive both the default view and the buttons
        avail = await asyncio.to_thread(cstats.available_formats, pitch, weather)
        if not avail:
            if weather:
                return await ctx.send(f"📭 No matches recorded on **{pitch}** in **{weather}** yet.")
            if pitch:
                return await ctx.send(f"📭 No matches recorded on **{pitch}** yet.")
            return await ctx.send("📭 No conditions recorded yet — finish some matches first!")

        fmt = "t20" if "t20" in avail else avail[0]
        show_toss = _is_server_pro(ctx.author, ctx.guild)   # toss/bat-first win% = pros only
        embed = await asyncio.to_thread(_conditions_embed, pitch, weather, fmt, show_toss)
        view = ConditionsView(pitch, weather, fmt, avail, show_toss) if len(avail) > 1 else None
        await ctx.send(embed=embed, view=view)

    @commands.command(name="conditionsreset",
                      help="[OWNER] Wipe every stored pitch/weather record.\nUsage: conditionsreset")
    async def conditionsreset(self, ctx):
        if ctx.author.id not in OWNER_IDS:
            return await ctx.send("❌ Owner only.")
        ok = await asyncio.to_thread(cstats.reset)
        await ctx.send("🧹 Conditions tracker wiped." if ok else "❌ Reset failed — check MONGO_URI / logs.")

    @commands.command(name="exportstats", aliases=["exps"],
                      help="[OWNER] DM yourself the global stats json backup.\nUsage: exportstats")
    async def exportstats(self, ctx):
        if ctx.author.id not in OWNER_IDS:
            return await ctx.send("❌ Owner only.")
        if not gstats.player_count():
            return await ctx.send("📭 Nothing to export yet.")
        path = gstats.flush_to_disk()
        try:
            await ctx.author.send(f"📦 Global stats backup — **{gstats.player_count()}** players:",
                                  file=discord.File(path, filename="global_stats.json"))
        except discord.Forbidden:
            return await ctx.send("❌ Couldn't DM you — check your DM privacy settings.")
        gstats.clear_dirty()
        if ctx.guild:
            await ctx.send("📬 Backup sent to your DMs.")

    @commands.command(name="syncstats", aliases=["gssync", "pushstats", "syncgs"],
                      help="[OWNER] Push the global stats to MongoDB now (they also save there automatically after every match).\n"
                           "`syncstats` — write memory → MongoDB\n"
                           "`syncstats pull` — reload memory ← MongoDB (discards unsaved memory state)\n"
                           "`syncstats status` — what MongoDB is holding right now\n"
                           "Usage: syncstats [pull|status]")
    async def syncstats(self, ctx, mode: str = "push"):
        if ctx.author.id not in OWNER_IDS:
            return await ctx.send("❌ Owner only.")
        mode = mode.lower()
        if mode not in ("push", "pull", "status"):
            return await ctx.send("❌ Mode must be `pull` or `status` — or leave it out to push.")

        if mode == "status":
            info = await asyncio.to_thread(gstats.mongo_status)
            if not info.get("ok"):
                return await ctx.send(f"❌ Couldn't reach MongoDB: `{info.get('error')}`")
            doc = info.get("doc")
            if not doc:
                return await ctx.send(f"📭 MongoDB holds **no** stats doc yet — **{info['memory_players']}** "
                                      f"players in memory. Run `cv syncstats` to write them.")
            ts = doc.get("updated")
            when = f"<t:{int(ts)}:R>" if ts else "unknown"
            warn = f"\n⚠️ last error: `{info['last_error']}`" if info.get("last_error") else ""
            return await ctx.send(
                f"🗄️ **MongoDB global stats**\n"
                f"• stored: **{doc.get('players', '?')}** players · {doc.get('bytes', 0) / 1024:.1f} KB\n"
                f"• in memory: **{info['memory_players']}** players\n"
                f"• last written: {when}{warn}")

        if mode == "pull":
            store = await asyncio.to_thread(gstats.pull_from_mongo)
            if store is None:
                return await ctx.send("❌ Nothing to pull — MongoDB has no valid stats doc (or is unreachable).")
            n = gstats.replace_store(store)
            return await ctx.send(f"⬇️ Pulled **{n}** players from MongoDB into memory (and refreshed the local cache).")

        ok, msg = await asyncio.to_thread(gstats.push_to_mongo)
        await ctx.send(f"⬆️ {msg}." if ok else f"❌ {msg}.")

    @commands.command(name="importstats", aliases=["imps"],
                      help="[OWNER] Fold an exported json backup into the global stats. MERGES by default, so matches recorded after a restart survive; add `replace` to overwrite everything with the file instead.\nUsage: importstats [replace] (attach global_stats.json to the message)")
    async def importstats(self, ctx, mode: str = "merge"):
        if ctx.author.id not in OWNER_IDS:
            return await ctx.send("❌ Owner only.")
        if not ctx.message.attachments:
            return await ctx.send("❌ Attach the exported `global_stats.json` to the command message.")
        mode = mode.lower()
        if mode not in ("merge", "replace"):
            return await ctx.send("❌ Mode must be `replace` — or leave it out to merge.")
        raw = await ctx.message.attachments[0].read()
        ok, msg = gstats.import_raw(raw, mode)
        await ctx.send(f"✅ {msg}." if ok else f"❌ {msg}.")

    @commands.command(name="playerlist", aliases=["pl"], help="Download full player database grouped by tier.\nUsage: playerlist")
    async def playerlist(self, ctx):
        players = get_all_players()
        if not players:
            return await ctx.send("❌ Player database is empty.")
        txt = _build_playerlist_txt(players)
        buf = io.BytesIO(txt.encode("utf-8"))
        buf.seek(0)
        await ctx.send(
            f"📋 **Player Database** — {len(players)} players across 6 tiers.\nPlayers within each tier are shuffled.",
            file=discord.File(fp=buf, filename="cricverse_players.txt")
        )

    @commands.command(name="playerlistcompact", aliases=["pla"], help="Download full player database grouped by tier, names comma-separated.\nUsage: pla")
    async def playerlistcompact(self, ctx):
        players = get_all_players()
        if not players:
            return await ctx.send("❌ Player database is empty.")
        txt = _build_playerlist_csv_txt(players)
        buf = io.BytesIO(txt.encode("utf-8"))
        buf.seek(0)
        await ctx.send(
            f"📋 **Player Database (compact)** — {len(players)} players across 6 tiers.\nPlayers within each tier are shuffled, comma-separated.",
            file=discord.File(fp=buf, filename="cricverse_players_compact.txt")
        )

    @commands.command(name="playerlistratings", aliases=["plr", "plratings"], help="[OWNER] Download the full player database WITH ratings.\nUsage: plr")
    async def playerlistratings(self, ctx):
        if ctx.author.id not in OWNER_IDS:
            return await ctx.send("❌ Owner only.")
        players = get_all_players()
        if not players:
            return await ctx.send("❌ Player database is empty.")
        txt = _build_playerlist_ratings_txt(players)
        buf = io.BytesIO(txt.encode("utf-8"))
        buf.seek(0)
        await ctx.send(
            f"📊 **Player Database — WITH RATINGS** ({len(players)} players, sorted by OVR).\n-# Owner-only · global DB ratings.",
            file=discord.File(fp=buf, filename="cricverse_players_ratings.txt")
        )

    @commands.command(name="counts", aliases=["matchcounts"], help="Show the total number of matches played per format.\nUsage: counts")
    async def counts(self, ctx):
        c = get_match_counts()
        await ctx.send(
            f"📊 **Matches Played on CricVerse**\n"
            f"⚡ T20: **{c['t20']}**\n"
            f"🏆 ODI: **{c['odi']}**\n"
            f"🎩 TEST: **{c['test']}**"
        )

    @commands.command(name="setcount", aliases=["sc"], help="[ADMIN] Set the match counter for a format.\nUsage: setcount <t20|odi|test> <number>")
    async def setcount(self, ctx, fmt: str = None, count: str = None):
        is_owner = ctx.author.id in OWNER_IDS
        is_admin_user = is_owner or str(ctx.author.id) in get_auth_admins()
        if not is_admin_user:
            return await ctx.send("❌ Admin or owner only.")

        fmt_key = (fmt or "").lower().strip()
        if fmt_key not in ("t20", "odi", "test"):
            return await ctx.send("❌ Format must be one of: `t20`, `odi`, `test`\nExample: `cv setcount t20 150`")

        try:
            n = int(count)
            if n < 0: raise ValueError
        except (TypeError, ValueError):
            return await ctx.send("❌ Count must be a non-negative integer.\nExample: `cv setcount t20 150`")

        old = get_match_counts().get(fmt_key, 0)
        _set_match_count(fmt_key, n)
        await ctx.send(f"✅ **{fmt_key.upper()}** count updated: `{old}` → `{n}`")

    @commands.command(name="searchplayer", aliases=["sp"], help="Search for a player in the Cloud DB.\nUsage: searchplayer <name>")
    async def searchplayer(self, ctx, *, name: str):
        search_query = name.strip()
        all_players = get_all_players()
        player_names = [p["name"] for p in all_players]

        if not all_players:
            return await ctx.send("❌ Error: Cache is empty.")

        show_ratings = _can_see_ratings(ctx.author.id, ctx.channel.id)

        class FakeFollowup:
            async def send(self, *args, **kwargs):
                await ctx.send(*args, **kwargs)
        class FakeInteraction:
            def __init__(self): self.followup = FakeFollowup()

        # Show THIS server's overridden ratings/OVR if the player has a server override.
        _sid = str(ctx.guild.id) if ctx.guild else None
        def _disp(p):
            return apply_server_overrides([p], _sid)[0]
        async def _send_profile(p):
            await send_player_profile(FakeInteraction(), _disp(p), show_ratings)
            if show_ratings and _sid and p["name"].lower() in get_server_overrides(_sid):
                await ctx.send(f"-# 🎚️ Showing **{ctx.guild.name}** server-override ratings for **{p['name']}** — the global DB value is different.")

        exact = next((p for p in all_players if p["name"].lower() == search_query.lower()), None)
        if exact:
            return await _send_profile(exact)

        subs = [p for p in all_players if search_query.lower() in p["name"].lower()]
        fuzz = difflib.get_close_matches(search_query, player_names, n=1, cutoff=0.2)

        if not subs and not fuzz:
            return await ctx.send(f"❌ Player `{search_query}` not found in the database.")

        if len(subs) == 1 and not fuzz:
            return await _send_profile(subs[0])

        best_name = fuzz[0] if fuzz else subs[0]["name"]
        other = [p["name"] for p in subs if p["name"] != best_name]
        msg = f"🔍 **Not found exactly.**\n💡 **Best Match:** `{best_name}`\n👉 Rerun: `cv searchplayer \"{best_name}\"`"
        if other:
            msg += "\n\n📂 **Alternatives:**\n" + "\n".join(f"• {o}" for o in other[:5])
        await ctx.send(msg)
