"""Draft, saved teams, best XI and pitch, dummy runs."""
import discord
from discord.ext import commands
import random
import asyncio
import os
import time
from league.tournament_manager import ALL_PITCHES, ALL_WEATHER
from core.subscription_manager import (
    get_all_players, get_draft_stats, save_custom_team, get_custom_team, delete_custom_team,
    list_custom_teams,
)
from core.owners import OWNER_IDS
from cricverse.state import active_drafts, active_games, active_setups
from cricverse.dummy import _DUMMY_RUN, _dummy_embed
from cricverse.views.setup import _saved_team_lineup, format_xi_display, parse_pasted_roster
from cricverse.cogs.base import PrefixCogBase


class DraftCog(PrefixCogBase):

    # DRAFT MODE (blind, knowledge-based)
    @commands.group(name="draft", invoke_without_command=True,
                    help="Blind player draft → interactive match. Answer by typing a name.\nUsage: draft [@opponent]   (no opponent = vs AI)   ·   draft lb")
    async def draft(self, ctx, opponent: discord.Member = None):
        if not ctx.guild:
            return await ctx.send("❌ Use draft inside a server.")
        if ctx.channel.id in active_games or ctx.channel.id in active_setups or ctx.channel.id in active_drafts:
            return await ctx.send("❌ A match or draft is already running here. Use `cv endmatch` first.")
        if opponent:
            if opponent.bot:
                return await ctx.send("❌ Can't draft against a bot account. Leave blank to play **vs AI**.")
            if opponent.id == ctx.author.id:
                return await ctx.send("❌ You can't draft against yourself.")
        await self._run_draft(ctx, ctx.author, opponent)

    @draft.command(name="lb", aliases=["leaderboard", "wins"], help="Draft win leaderboard (vs-AI tracked separately).\nUsage: cvd lb")
    async def draft_lb(self, ctx):
        stats = get_draft_stats()
        if not stats:
            return await ctx.send("📋 No drafts played yet. Start one with `cvd @opponent` (or `cvd` vs AI).")
        rows = sorted(stats.items(), key=lambda kv: (kv[1].get("wins", 0), -kv[1].get("losses", 0)), reverse=True)
        rows = [r for r in rows if (r[1].get("wins", 0) or r[1].get("losses", 0))]   # PvP players only
        lines = []
        for i, (uid, r) in enumerate(rows[:15], 1):
            w, l = r.get("wins", 0), r.get("losses", 0)
            tot = w + l
            pct = f"{(w / tot * 100):.0f}%" if tot else "—"
            medal = {1: "🥇", 2: "🥈", 3: "🥉"}.get(i, f"`{i:>2}`")
            lines.append(f"{medal} **{r.get('name', '?')}** — {w}W / {l}L · {pct}")
        embed = discord.Embed(title="🏆 Draft Leaderboard — PvP Wins",
                              description="\n".join(lines) or "No PvP drafts yet.", color=discord.Color.gold())
        me = stats.get(str(ctx.author.id))
        if me and (me.get("ai_wins", 0) or me.get("ai_losses", 0)):
            embed.add_field(name="Your vs-AI record (separate)",
                            value=f"{me.get('ai_wins', 0)}W / {me.get('ai_losses', 0)}L", inline=False)
        embed.set_footer(text="Only 1v1 drafts count toward the leaderboard · vs-AI is tracked separately")
        await ctx.send(embed=embed)

    @commands.command(name="saveteam", aliases=["setteam", "customteam"], help="[Admin] Save a custom XI preset globally (loadable by name at the XI step in any server).\nUsage: saveteam \"<name>\"  then paste 11 player names (optionally up to 5 more as impact players)")
    async def saveteam(self, ctx, *, name: str = None):
        if not ctx.guild:
            return await ctx.send("❌ Use this inside a server.")
        if not self._team_admin(ctx):
            return await ctx.send("🔒 Only **server admins** or **Server Pro** users can save teams. Anyone can view them with `cv teams` and load them at the XI step.")
        name = (name or "").strip()[:24]
        if not name:
            return await ctx.send("❌ Give it a name, e.g. `cv saveteam \"RCB\"`.")
        if name.lower() == "default":
            return await ctx.send("❌ `default` is reserved — pick another name.")
        await ctx.send(
            f"📋 Reply with the **11 player names** for **{name}** (one per line). You have 3 minutes.\n"
            f"-# 💡 Optional: add up to **5 more names** after the 11 as **impact players** — they're only used in impact-mode matches and ignored otherwise."
        )
        def check(m):
            return m.author.id == ctx.author.id and m.channel.id == ctx.channel.id and m.content.strip()
        try:
            msg = await self.bot.wait_for("message", timeout=180.0, check=check)
        except asyncio.TimeoutError:
            return await ctx.send("⏳ Timed out — run `cv saveteam` again.")
        parsed, missing, *_cap = parse_pasted_roster(msg.content, get_all_players())
        players = parsed[:11]
        impact = parsed[11:16]
        if missing or len(players) < 11:
            err = f"❌ Need **11 valid players** ({len(players)}/11 found).\n"
            if missing:
                err += f"Not in DB: {', '.join(missing)}\n"
            return await msg.reply(err + "Fix the names and run `cv saveteam` again.")
        save_custom_team(name, [p["name"] for p in players], [p["name"] for p in impact],
                         [p["name"] for p in players + impact if p.get("avoid_bowl")])
        out = f"✅ Saved team **{name}**! Load it in any match by typing **{name}** at the XI step.\n\n{format_xi_display(players)}"
        if impact:
            out += "\n\n**Impact players:**\n" + format_xi_display(impact)
        await msg.reply(out)
        await self._log_team_action(ctx, "Saved", name, players, impact)

    @commands.command(name="teams", aliases=["customteams", "myteams"], help="List all saved custom teams (shared globally across servers).\nUsage: teams")
    async def teams(self, ctx):
        t = list_custom_teams()
        if not t:
            embed = discord.Embed(
                title="📋 Saved Teams",
                description="No saved teams yet.\nAn admin can create one with `cv saveteam \"<name>\"`.",
                color=0x5865F2,
            )
            return await ctx.send(embed=embed)

        teams_sorted = sorted(t.values(), key=lambda x: x["name"].lower())
        lines = []
        for i, v in enumerate(teams_sorted, 1):
            n_xi = len(v.get("players", []))
            n_imp = len(v.get("impact", []))
            badge = f" · ⚡ {n_imp} impact" if n_imp else ""
            warn = " ⚠️" if n_xi < 11 else ""
            lines.append(f"`{i:>2}.` **{v['name']}** — {n_xi}/11 players{badge}{warn}")

        embed = discord.Embed(
            title=f"📋 Saved Teams — {ctx.guild.name}",
            description="\n".join(lines),
            color=0x5865F2,
        )
        embed.set_footer(text="Type a team's name at the XI step to load it · cv team \"<name>\" to view the full XI")
        await ctx.send(embed=embed)

    @commands.command(name="team", aliases=["viewteam"], help="View a saved custom team's XI.\nUsage: team \"<name>\"")
    async def team(self, ctx, *, name: str = None):
        ct = get_custom_team(name or "")
        if not ct:
            return await ctx.send(f"❌ No saved team named **{name}**. See `cv teams`.")
        players, impact, missing_xi, missing_impact = _saved_team_lineup(ct)
        gone = missing_xi + missing_impact
        note = f"\n⚠️ No longer in DB: {', '.join(gone)}" if gone else ""
        out = f"📋 **{ct['name']}**\n{format_xi_display(players)}"
        if impact:
            out += "\n\n**Impact players:**\n" + format_xi_display(impact)
        await ctx.send(out + note)

    @commands.command(name="deleteteam", aliases=["delteam", "removeteam"], help="[Admin] Delete a saved custom team.\nUsage: deleteteam \"<name>\"")
    async def deleteteam(self, ctx, *, name: str = None):
        if not ctx.guild:
            return await ctx.send("❌ Use this inside a server.")
        if not self._team_admin(ctx):
            return await ctx.send("🔒 Only **server admins** or **Server Pro** users can delete teams.")
        if delete_custom_team(name or ""):
            await ctx.send(f"🗑️ Deleted saved team **{name}**.")
        else:
            await ctx.send(f"❌ No saved team named **{name}**.")

    @commands.command(name="editteam", aliases=["updateteam"], help="[Admin] Replace a saved team's XI with a fresh 11.\nUsage: editteam \"<name>\"  then paste the new 11 player names")
    async def editteam(self, ctx, *, name: str = None):
        if not ctx.guild:
            return await ctx.send("❌ Use this inside a server.")
        if not self._team_admin(ctx):
            return await ctx.send("🔒 Only **server admins** or **Server Pro** users can edit teams.")
        ct = get_custom_team(name or "")
        if not ct:
            return await ctx.send(f"❌ No saved team named **{name}**. See `cv teams`, or create one with `cv saveteam`.")
        cur, *_ = _saved_team_lineup(ct)
        await ctx.send(
            f"✏️ Editing **{ct['name']}** — current XI:\n{format_xi_display(cur)}\n\n"
            f"Reply with the **new 11 player names** (one per line). You have 3 minutes. Type `cancel` to abort.\n"
            f"-# 💡 Optional: add up to **5 more names** after the 11 as **impact players** (used only in impact-mode matches)."
        )
        def check(m):
            return m.author.id == ctx.author.id and m.channel.id == ctx.channel.id and m.content.strip()
        try:
            msg = await self.bot.wait_for("message", timeout=180.0, check=check)
        except asyncio.TimeoutError:
            return await ctx.send("⏳ Timed out — `cv editteam` again. Team unchanged.")
        if msg.content.strip().lower() == "cancel":
            return await msg.reply("❎ Cancelled — team unchanged.")
        parsed, missing, *_cap = parse_pasted_roster(msg.content, get_all_players())
        players = parsed[:11]
        impact = parsed[11:16]
        if missing or len(players) < 11:
            err = f"❌ Need **11 valid players** ({len(players)}/11 found). Team unchanged.\n"
            if missing:
                err += f"Not in DB: {', '.join(missing)}\n"
            return await msg.reply(err + "Fix the names and run `cv editteam` again.")
        save_custom_team(ct["name"], [p["name"] for p in players], [p["name"] for p in impact],
                         [p["name"] for p in players + impact if p.get("avoid_bowl")])
        out = f"✅ Updated **{ct['name']}**!\n\n{format_xi_display(players)}"
        if impact:
            out += "\n\n**Impact players:**\n" + format_xi_display(impact)
        await msg.reply(out)
        await self._log_team_action(ctx, "Edited", ct["name"], players, impact)

    @commands.command(name="bestpitch", aliases=["bp", "homepitch"], help="[OWNER] Find the pitch your squad is strongest on (vs any opponent style).\nUsage: bestpitch → paste squad")
    async def bestpitch(self, ctx):
        if ctx.author.id not in OWNER_IDS:
            return await ctx.send("🔒 Owner only.")

        squad = await self._roster_collect(
            ctx, "🏟️ **Best Pitch Finder** (owner) — paste your **SQUAD** (11–30 names, "
            "one per line). You have 3 minutes.", 30, 11, "Your SQUAD")
        if squad is None:
            return await ctx.send("⏳ Timed out — run `cv bestpitch` again.")

        working = await ctx.send("🏟️ Finding the pitch your team is strongest on… (~7s)")
        try:
            hp = await self._optimize_in_subprocess("best_home_pitch", squad)
        except Exception as ex:
            return await working.edit(content=f"❌ Error: {ex}")

        f = hp["field"][hp["best"]]
        worst_kind = min(f, key=f.get)
        best_avg = sum(f.values()) / len(f)
        lines = []
        for p in hp["ranked"][:8]:
            ff = hp["field"][p]
            lines.append(f"`{p:<10}` adv **{sum(ff.values()) / len(ff):.0f}%** · "
                         f"floor {min(ff.values()):.0f}% · "
                         f"[bal{ff['balanced']:.0f} spin{ff['spin']:.0f} "
                         f"pace{ff['pace']:.0f} bat{ff['bat']:.0f}]")
        e = discord.Embed(
            title=f"🏟️ Best HOME pitch: {hp['best']}", color=0x3498db,
            description=(f"The deck your squad is strongest on: **{best_avg:.0f}%** "
                        f"average advantage, and even its toughest matchup "
                        f"(**{worst_kind}-strong**) is still a win at "
                        f"**{f[worst_kind]:.0f}%** — no style can exploit it.\n\n"
                        f"**Top decks (advantage + floor):**\n" + "\n".join(lines)))
        e.set_footer(text=f"Squad {len(squad)} · team OVR {hp['ref_ovr']} · owner-only · "
                          f"ranked by average advantage + worst-case floor")
        await working.edit(content=None, embed=e)

    @commands.command(name="bestxi", aliases=["bxi", "optimizexi"], help="[OWNER] Find the best XI from your squad for a chosen pitch vs an opponent.\nUsage: bestxi [odi]  → paste squad → pick pitch + what the other team is good at (or paste their XI).\nDefaults to T20; pass `odi` for 50 overs.")
    async def bestxi(self, ctx, fmt: str = None):
        if ctx.author.id not in OWNER_IDS:
            return await ctx.send("🔒 Owner only.")
        from tools.lineup_optimizer import PITCHES, category

        is_odi = (fmt or "").strip().lower() in ("odi", "50", "od", "50ov")
        format_overs = 50 if is_odi else 20
        fmt_label = "ODI · 50 ov" if is_odi else "T20 · 20 ov"

        # 1) squad (with confirm)
        squad = await self._roster_collect(
            ctx, f"🧠 **Best XI Finder** ({fmt_label}, owner) — paste your **SQUAD** "
            f"(11–30 names, one per line). You have 3 minutes.", 30, 11, "Your SQUAD")
        if squad is None:
            return await ctx.send("⏳ Timed out — run `cv bestxi` again.")

        # 2) pitch + opponent picker
        class _BestXIView(discord.ui.View):
            def __init__(self):
                super().__init__(timeout=240)
                self.pitch = None
                self.opp = None
                self.weather = "Clear"
                self.go = False
                self.ps = discord.ui.Select(
                    placeholder="1) Pick the PITCH…",
                    options=[discord.SelectOption(label=p, value=p) for p in PITCHES][:25])
                self.osel = discord.ui.Select(
                    placeholder="2) The opponent is strong at…",
                    options=[
                        discord.SelectOption(label="Balanced side", value="balanced", emoji="⚖️"),
                        discord.SelectOption(label="Spin-strong", value="spin", emoji="🌀"),
                        discord.SelectOption(label="Pace-strong", value="pace", emoji="🔥"),
                        discord.SelectOption(label="Batting-heavy", value="bat", emoji="🏏"),
                        discord.SelectOption(label="Enter their exact XI", value="custom", emoji="📝"),
                    ])
                self.wsel = discord.ui.Select(
                    placeholder="3) WEATHER (optional · default Clear)…",
                    options=[discord.SelectOption(label=w, value=w,
                             default=(w == "Clear")) for w in ALL_WEATHER][:25])
                self.ps.callback = self._p
                self.osel.callback = self._o
                self.wsel.callback = self._w
                self.add_item(self.ps)
                self.add_item(self.osel)
                self.add_item(self.wsel)

            async def interaction_check(self, it):
                if it.user.id != ctx.author.id:
                    await it.response.send_message("Not your panel.", ephemeral=True)
                    return False
                return True

            async def _p(self, it):
                self.pitch = self.ps.values[0]
                await it.response.defer()

            async def _o(self, it):
                self.opp = self.osel.values[0]
                await it.response.defer()

            async def _w(self, it):
                self.weather = self.wsel.values[0]
                await it.response.defer()

            @discord.ui.button(label="Find Best XI", style=discord.ButtonStyle.success, emoji="🧠")
            async def run_btn(self, it, btn):
                if not self.pitch or not self.opp:
                    return await it.response.send_message(
                        "Pick a pitch AND an opponent type first.", ephemeral=True)
                self.go = True
                await it.response.defer()
                self.stop()

        view = _BestXIView()
        panel = await ctx.send(
            f"✅ Squad: **{len(squad)} players**. Now choose the **pitch** and **opponent**, "
            f"then hit **Find Best XI**.", view=view)
        await view.wait()
        if not view.go:
            return await panel.edit(content="⏳ Timed out — run `cv bestxi` again.", view=None)
        await panel.edit(view=None)

        # 3) opponent: a style, or an explicit XI (with confirm)
        opp_spec = view.opp
        if view.opp == "custom":
            opp_players = await self._roster_collect(
                ctx, "📝 Paste the **opponent's 11** (one per line; end a line with "
                "` L` if they use less-bowling on that player). 3 minutes.",
                11, 11, "Opponent XI")
            if opp_players is None:
                return await ctx.send("⏳ Timed out — run `cv bestxi` again.")
            opp_spec = opp_players[:11]

        opp_label = "their XI" if view.opp == "custom" else f"a {view.opp}-strong side"
        job = {}

        class _CancelView(discord.ui.View):
            def __init__(self):
                super().__init__(timeout=3600)
                self.cancelled = False

            async def interaction_check(self, it):
                if it.user.id != ctx.author.id:
                    await it.response.send_message("Not your panel.", ephemeral=True)
                    return False
                return True

            @discord.ui.button(label="Cancel", style=discord.ButtonStyle.danger, emoji="🛑")
            async def cancel_btn(self, it, btn):
                self.cancelled = True
                p = job.get("proc")
                if p and p.returncode is None:
                    import signal
                    try:
                        # Kill the whole session: the worker fans out over a
                        # multiprocessing pool, and killing just the parent
                        # would orphan the pool children mid-simulation.
                        os.killpg(os.getpgid(p.pid), signal.SIGKILL)
                    except (OSError, ProcessLookupError):
                        p.kill()
                await it.response.defer()
                self.stop()

        cview = _CancelView()
        base_msg = (f"🧠 Simulating the best **{fmt_label}** XI on **{view.pitch}** "
                    f"({view.weather}) vs {opp_label}…")
        working = await ctx.send(base_msg + " **0%**", view=cview)

        import time
        last_edit = [0.0]

        async def on_prog(pct):
            # Throttle Discord edits (rate limits); the final state is written
            # by the result/cancel path, so dropped ticks don't matter.
            now = time.monotonic()
            if now - last_edit[0] < 4 or cview.cancelled or pct >= 100:
                return
            last_edit[0] = now
            try:
                await working.edit(content=f"{base_msg} **{pct}%**")
            except discord.HTTPException:
                pass

        try:
            r = await self._optimize_in_subprocess(
                "recommend_xi", squad, view.pitch, opp_spec,
                view.weather, format_overs, on_progress=on_prog, proc_box=job)
        except Exception as ex:
            cview.stop()
            if cview.cancelled:
                return await working.edit(content="🛑 Simulation cancelled.", view=None)
            return await working.edit(content=f"❌ Error: {ex}", view=None)
        cview.stop()

        # 4) format result
        cap = r["captain"]["name"] if r["captain"] else "-"
        imp = r["impact"]
        rows = []
        for i, p in enumerate(r["order"], 1):
            wk = " (WK)" if "WK" in p["role"] else ""
            c = " 🧢" if p["name"] == cap else ""
            lb = " 🚫L" if p.get("avoid_bowl") else ""
            rows.append(f"`{i:>2}.` {p['name']}{wk} · {p['bat']}/{p['bowl']}{c}{lb}")
        e = discord.Embed(title=f"🧠 Best XI ({fmt_label}) · {view.pitch} / {view.weather} "
                                f"vs {opp_label}",
                          description="\n".join(rows), color=0x2ecc71)
        e.add_field(name="🧢 Captain", value=cap, inline=True)
        if imp:   # impact player is a T20-only rule - omit the field for ODIs
            e.add_field(name="⚡ Impact Player",
                        value=f"{imp['name']} ({category(imp)})", inline=True)
        e.add_field(name="Win %", value=f"{r['winpct']:.0f}%", inline=True)
        if r.get("l_tags"):
            e.add_field(name="🚫 Less bowling (L)",
                        value=", ".join(r["l_tags"]) + " — keeping them out of the "
                        "main attack raises your win%", inline=False)
        toss = r.get("toss")
        if toss:
            e.add_field(
                name="🪙 Win the toss →",
                value=f"**{toss['decision']}**  (bat {toss['bat_first']:.0f}% · "
                      f"field {toss['field_first']:.0f}%)", inline=False)
        if r["benched"]:
            e.add_field(name="Left out",
                        value=", ".join(p["name"] for p in r["benched"][:14]), inline=False)
        e.set_footer(text=f"{fmt_label} · squad {len(squad)} · team OVR {r['ref_ovr']} · "
                          f"owner-only · batting order optimised for this deck")
        await working.edit(content=None, embed=e, view=None)

    @commands.command(name="dummyrun", aliases=["datafarm", "dummytourney", "dfarm"],
                      help="[OWNER] Farm GS + pitch/weather data fast.\nDrafts balanced XIs from ~70% of the player DB and plays N headless matches across every pitch x weather - feeds global stats + the conditions tracker, saves NO scorecards.\nUsage: dummyrun <matches> [pool%] [t20|odi|test|both|all] [fast|slow]  ·  dummyrun status  ·  dummyrun stop\nformat (default t20): test = 5-day Tests (red ball). both = an even T20+ODI mix, all = an even T20+ODI+Test mix - every format cycles conditions independently. fast (default) batches writes for large N; slow writes per match.\nExamples: `dummyrun 500` · `dummyrun 5000 0.8 odi` · `dummyrun 1000 test` · `dummyrun 4000 both` · `dummyrun 3000 all` · `dummyrun 200 slow` · `dummyrun stop`")
    async def dummyrun(self, ctx, *args):
        if ctx.author.id not in OWNER_IDS:
            return await ctx.send("❌ Owner only.")

        sub = (args[0].lower() if args else "")
        if sub in ("stop", "cancel"):
            if _DUMMY_RUN.get("active"):
                _DUMMY_RUN["cancel"] = True
                return await ctx.send("🛑 Stopping the dummy run after the current batch…")
            return await ctx.send("ℹ️ No dummy run is active.")
        if sub in ("status", "info"):
            if not _DUMMY_RUN.get("active"):
                return await ctx.send("ℹ️ No dummy run is active.")
            return await ctx.send(embed=_dummy_embed("running"))
        if _DUMMY_RUN.get("active"):
            return await ctx.send("⚠️ A dummy run is already in progress. Use `cv dummyrun status` or `cv dummyrun stop`.")

        # Parse (order-independent after matches): <matches> [pool% 0-1 or 0-100]
        # [t20|odi|test|both|all] [fast|slow].
        total, frac, mode, fmt = None, 0.70, "fast", "t20"
        for tok in args:
            t = tok.lower()
            if t in ("fast", "slow"):
                mode = t
            elif t in ("t20", "t"):
                fmt = "t20"
            elif t in ("odi", "od"):
                fmt = "odi"
            elif t in ("test", "tst", "5day"):
                fmt = "test"
            elif t in ("both", "mix", "t20+odi", "odi+t20"):
                fmt = "both"
            elif t in ("all", "all3", "everything"):
                fmt = "all"
            elif total is None and tok.isdigit():
                total = int(tok)
            else:
                try:
                    f = float(tok)
                    frac = f / 100.0 if f > 1 else f      # accept 70 or 0.7
                except ValueError:
                    pass
        if total is None:
            return await ctx.send("Usage: `cv dummyrun <matches> [pool%] [t20|odi|test|both|all] [fast|slow]` · `cv dummyrun status` · `cv dummyrun stop`")
        if total <= 0:
            return await ctx.send("❌ Number of matches must be a positive integer.")
        frac = min(max(frac, 0.05), 1.0)

        from league import dummy_run as dr
        all_players = [dict(p) for p in get_all_players()]   # copy - never mutate the DB cache
        if len(all_players) < 22:
            return await ctx.send("❌ Need at least 22 players in the DB to field two teams.")

        rng = random.Random()
        pool = dr.select_pool(all_players, frac, rng)
        feas = dr.feasibility(pool)
        if not feas["ok"]:
            return await ctx.send(f"❌ Pool too lopsided to field balanced XIs (short buckets: {feas['short']}). "
                                  f"Try a larger pool%.")
        buckets = dr.bucketize(pool)
        pitches = list(ALL_PITCHES); rng.shuffle(pitches)
        weathers = list(ALL_WEATHER); rng.shuffle(weathers)
        n_formats = {"both": 2, "all": 3}.get(fmt, 1)
        combos_possible = len(pitches) * len(weathers) * n_formats   # PW docs = pitch×weather×format
        fmt_label = {"t20": "T20", "odi": "ODI", "test": "Test",
                     "both": "T20+ODI", "all": "T20+ODI+Test"}[fmt]

        _DUMMY_RUN.clear()
        _DUMMY_RUN.update({
            "active": True, "cancel": False, "done": 0, "total": total, "mode": mode,
            "fmt": fmt, "fmt_label": fmt_label,
            "db": len(all_players), "pool": len(pool), "frac": frac,
            "featured": set(), "combos": set(), "combos_possible": combos_possible,
            "started": time.time(), "by": ctx.author.id,
        })
        note = ""
        if total < combos_possible:
            note = f"\n-# {total} < {combos_possible} pitch×weather×format cells — not every one will be hit this run."
        msg = await ctx.send(
            f"⚙️ **Dummy run started** — {total:,} headless **{fmt_label}** matches (**{mode}** mode).\n"
            f"-# pool {len(pool):,}/{len(all_players):,} players ({frac:.0%}) · balanced XIs · "
            f"feeds GS + PW · no scorecards saved.{note}",
            embed=_dummy_embed("running"))
        # Background task (ref held in _DUMMY_RUN so it can't be GC'd): the loop yields
        # the event loop between batches so the bot stays responsive.
        _DUMMY_RUN["task"] = self.bot.loop.create_task(
            self._dummy_worker(msg, buckets, pitches, weathers, total, rng, mode, fmt))
