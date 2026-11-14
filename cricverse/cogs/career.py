"""Career mode and the club match lobby."""
import asyncio
import discord
from discord.ext import commands
import csv
import io
from core.subscription_manager import is_channel_restricted
from core.owners import OWNER_IDS
from cricverse.access import (
    CM, _CAREER_OK, _CAREER_SOON, _attr_bar, _can_use_career, _career_attrs, _is_career_staff,
    _is_premium, _sync_tier_role, _tier_embed_color, career_clubs, career_condition,
    career_fielding, career_match, career_season, career_ui,
)
from cricverse.views.lobby import LeaderboardView, _build_lb_embed, _get_live_lobby, _lobby_embed
from cricverse.state import active_games, active_setups
from cricverse.models.match import _is_career_match
from cricverse.career_matches import (
    ScenarioConfirmView, start_club_match, start_debut_match, start_season_match,
)
from cricverse.cogs.base import PrefixCogBase
from core.render_pool import run_render


class CareerCog(PrefixCogBase):

    # ============================= CAREER MODE =============================
    @commands.command(name="start_career", aliases=["startcareer"], help="Create your career all-rounder.\nUsage: start_career")
    async def start_career(self, ctx):
        if not _can_use_career(ctx):
            return await ctx.send(_CAREER_SOON)
        if CM.get_career(ctx.author.id):
            return await ctx.send("❌ You already have a career! Use `cv profile` to view it.")
        view = career_ui.CareerCreateView(ctx.author.id, ctx.author.display_name)
        view.message = await ctx.send(
            f"🏏 **Start your Career, {ctx.author.display_name}!**\nEvery player is an **all-rounder** — "
            f"pick how you bowl and bat, then **name your player**:",
            view=view)

    @commands.command(name="profile", aliases=["card", "me"], help="View a player card.\nUsage: profile [@user]")
    async def profile(self, ctx, member: discord.Member = None):
        if not _can_use_career(ctx):
            return await ctx.send(_CAREER_SOON)
        target = member or ctx.author
        career = CM.get_career(target.id)
        if not career:
            who = "You don't" if target.id == ctx.author.id else f"{target.display_name} doesn't"
            return await ctx.send(f"❌ {who} have a career yet. Use `cv start_career` to begin.")
        await ctx.send(file=discord.File(await run_render(career_ui.render_career_card, career), "career_card.png"))

    @commands.command(name="leaderboard", aliases=["lb", "top", "rankings"], help="Career rankings — OVR / coins / club wins.\nUsage: leaderboard")
    async def leaderboard(self, ctx):
        if not _can_use_career(ctx):
            return await ctx.send(_CAREER_SOON)
        scope = "server" if ctx.guild else "global"
        view = LeaderboardView(ctx.guild, ctx.author.id, "ovr", scope)
        await ctx.send(embed=_build_lb_embed(ctx.guild, "ovr", scope, ctx.author.id), view=view)

    @commands.command(name="stats", aliases=["careerstats", "cstats"], help="View lifetime career statistics.\nUsage: stats [@user]")
    async def stats(self, ctx, member: discord.Member = None):
        if not _can_use_career(ctx):
            return await ctx.send(_CAREER_SOON)
        target = member or ctx.author
        career = CM.get_career(target.id)
        if not career:
            who = "You don't" if target.id == ctx.author.id else f"{target.display_name} doesn't"
            return await ctx.send(f"❌ {who} have a career yet. Use `cv start_career` to begin.")

        s = career.get("stats", CM._blank_stats())
        b, bw, fd = s["bat"], s["bowl"], s["field"]
        bt = CM.BOWLING_TYPES[career["bowling_type"]]["label"]
        ms = CM.MINDSETS[career["mindset"]]["label"]

        # Batting derived
        avg = f"{b['runs'] / b['outs']:.1f}" if b["outs"] else ("—" if not b["runs"] else f"{b['runs']:.1f}")
        sr  = f"{b['runs'] / b['balls'] * 100:.1f}" if b["balls"] else "—"
        hs  = f"{b['hs']}" + ("" if b["outs"] >= b["innings"] else "")  # plain HS
        # Bowling derived
        overs = f"{bw['balls'] // 6}.{bw['balls'] % 6}"
        b_avg = f"{bw['runs'] / bw['wickets']:.1f}" if bw["wickets"] else "—"
        econ  = f"{bw['runs'] / (bw['balls'] / 6):.2f}" if bw["balls"] else "—"
        best  = f"{bw['best_w']}/{bw['best_r']}" if bw.get("best_w") else "—"

        def line(k, v): return f"{k:<13}{v}"
        bat_block = "```\n" + "\n".join([
            line("Matches", b["matches"]),
            line("Innings", f"{b['innings']}  (NO {b['not_outs']})"),
            line("Runs", b["runs"]),
            line("High Score", hs),
            line("Average", avg),
            line("Strike Rate", sr),
            line("4s / 6s", f"{b['fours']} / {b['sixes']}"),
            line("50s / 100s", f"{b['fifties']} / {b['hundreds']}"),
        ]) + "\n```"
        bowl_block = "```\n" + "\n".join([
            line("Overs", overs),
            line("Wickets", bw["wickets"]),
            line("Best", best),
            line("Average", b_avg),
            line("Economy", econ),
            line("Maidens", bw["maidens"]),
        ]) + "\n```"
        field_block = f"🧤 **Catches:** {fd['catches']}   ·   **Stumpings:** {fd['stumpings']}"

        e = discord.Embed(
            title=f"📊 {career.get('username', target.display_name)} — Career Statistics",
            description=f"**OVR {career['ovr']}** · {career['tier']}  ·  {ms} batter / {bt} bowler",
            color=_tier_embed_color(career["tier"]))
        e.add_field(name="🏏 Batting", value=bat_block, inline=True)
        e.add_field(name="🎳 Bowling", value=bowl_block, inline=True)
        e.add_field(name="🧤 Fielding", value=field_block, inline=False)
        if b["matches"] == 0:
            e.set_footer(text="No matches yet — stats fill up as you play. Start with cv debut.")
        else:
            e.set_footer(text="Career Mode · lifetime totals")
        await ctx.send(embed=e)

    @commands.command(name="synctier", aliases=["tierrole"], help="Re-apply your tier role in this server.\nUsage: synctier")
    async def synctier(self, ctx):
        if not _can_use_career(ctx):
            return await ctx.send(_CAREER_SOON)
        career = CM.get_career(ctx.author.id)
        if not career:
            return await ctx.send("❌ Start a career first: `cv start_career`.")
        if ctx.guild is None:
            return await ctx.send("❌ Run this in a server, not DMs.")
        role, note = await _sync_tier_role(ctx.guild, ctx.author, career)
        if role and not note:
            await ctx.send(f"🎖️ You're set as **{career['tier']}** — {role.mention} applied.")
        elif role and note:
            await ctx.send(f"⚠️ {note}")
        else:
            await ctx.send(f"⚠️ Couldn't assign your tier role. {note or ''}")

    @commands.command(name="debut", help="Play your Academy Trial to unlock your card.\nUsage: debut")
    async def debut(self, ctx):
        if not _can_use_career(ctx):
            return await ctx.send(_CAREER_SOON)
        career = CM.get_career(ctx.author.id)
        if not career:
            return await ctx.send("❌ Start a career first: `cv start_career`.")
        if career.get("debut_done"):
            return await ctx.send("✅ You've already made your debut! Use `cv profile`.")
        if is_channel_restricted(str(ctx.channel.id)):
            return await ctx.send("❌ Matches are **disabled** in this channel.")
        await start_debut_match(ctx.channel, ctx.author, career)

    @commands.command(name="daily", aliases=["d"], help="Claim your daily coins (24h).\nUsage: daily  (alias: cv d)")
    async def daily(self, ctx):
        if not _can_use_career(ctx):
            return await ctx.send(_CAREER_SOON)
        career = CM.get_career(ctx.author.id)
        if not career:
            return await ctx.send("❌ Start a career first: `cv start_career`.")
        amount, err = CM.claim_daily(career)
        if err:
            return await ctx.send(err)
        CM.quest_progress(career, "daily", 1)
        CM.async_save_career(career)
        streak = career.get("daily_streak", {}).get("count", 1)
        streak_line = f"  ·  🔥 **{streak}-day streak**" + (" (max bonus!)" if streak - 1 >= CM.STREAK_BONUS_CAP_DAYS else f" (+{min(max(0, streak - 1), CM.STREAK_BONUS_CAP_DAYS) * CM.STREAK_BONUS_PER_DAY} bonus)") if streak > 1 else ""
        await ctx.send(f"🪙 **+{amount} coins!** Daily claimed. Balance: **{career['coins']:,}**.{streak_line}\n-# 📜 Quest progress updated — check `cv quests`. Claim daily to build your 🔥 streak bonus.")

    @commands.command(name="quests", aliases=["quest", "dq"], help="View & claim your 3 daily quests.\nUsage: quests")
    async def quests(self, ctx):
        if not _can_use_career(ctx):
            return await ctx.send(_CAREER_SOON)
        career = CM.get_career(ctx.author.id)
        if not career:
            return await ctx.send("❌ Start a career first: `cv start_career`.")
        claimed = CM.claim_quests(career)              # pay out anything ready
        rows = CM.quest_status(career)
        e = discord.Embed(
            title="📜 Daily Quests",
            description="3 random quests each day. Progress comes from matches & `cv scenario`.",
            color=discord.Color.blurple())
        for q, cur, done, ready in rows:
            icon = "✅" if done else ("🎁" if ready else "⬜")
            state = "**CLAIMED**" if done else (f"{cur}/{q['target']}")
            e.add_field(name=f"{icon} {q['desc']}", value=f"{state}  ·  **{q['reward']}** 🪙", inline=False)
        if claimed:
            tot = sum(q["reward"] for q in claimed)
            e.set_footer(text=f"🎉 Claimed {len(claimed)} quest(s) just now: +{tot} coins! Balance {career['coins']:,}.")
        else:
            e.set_footer(text=f"Balance: {career['coins']:,} 🪙  ·  resets daily.")
        await ctx.send(embed=e)

    @commands.command(name="scenario", aliases=["practice", "scn"], help="Play a solo scenario for coins + quest progress.\nUsage: scenario")
    async def scenario(self, ctx):
        if not _can_use_career(ctx):
            return await ctx.send(_CAREER_SOON)
        career = CM.get_career(ctx.author.id)
        if not career:
            return await ctx.send("❌ Start a career first: `cv start_career`.")
        if not career.get("debut_done"):
            return await ctx.send("❌ Make your debut first: `cv debut`.")
        if is_channel_restricted(str(ctx.channel.id)):
            return await ctx.send("❌ Matches are **disabled** in this channel.")
        if ctx.channel.id in active_games or ctx.channel.id in active_setups:
            return await ctx.send("❌ A match or setup is already running in this channel.")
        fee = CM.SCENARIO_ENTRY_FEE
        if career["coins"] < fee:
            return await ctx.send(f"❌ You need **{fee}** 🪙 to enter a scenario (you have {career['coins']:,}). Earn coins via `cv daily` and quests.")
        done = CM.scenarios_done_today(career)
        capped = done >= CM.SCENARIO_DAILY_CAP
        cap_line = ("⚠️ Daily coin cap reached — this one pays **0 coins**, but still counts for quests.\n"
                    if capped else f"📊 **{CM.SCENARIO_DAILY_CAP - done}** paid scenarios left today\n")
        e = discord.Embed(
            title="🎯 Play a Scenario?",
            description=(f"A solo challenge vs an AI Challenge XI — beat it to **profit**.\n"
                         f"🎚️ **Pick a difficulty** below, then **Bat** or **Bowl**.\n"
                         f"🏏 **Bat:** chase a target before you're out.\n"
                         f"🎳 **Bowl:** take the required wickets in your overs.\n\n"
                         f"🎟️ **Entry fee:** {fee} 🪙   (you have {career['coins']:,})\n"
                         f"🪙 **Reward:** scaled to your performance & difficulty — clear it to beat the fee; a poor effort forfeits it.\n"
                         f"{cap_line}"
                         f"📜 Feeds your daily quests. *(Scenario stats stay separate from `cv stats`.)*"),
            color=discord.Color.blurple())
        await ctx.send(embed=e, view=ScenarioConfirmView(ctx.author.id))

    @commands.command(name="weekly", help="[Premium/Booster] Weekly coins + 5% boost.\nUsage: weekly")
    async def weekly(self, ctx):
        if not _can_use_career(ctx):
            return await ctx.send(_CAREER_SOON)
        career = CM.get_career(ctx.author.id)
        if not career:
            return await ctx.send("❌ Start a career first: `cv start_career`.")
        if not _is_premium(ctx):
            return await ctx.send("🔒 **Weekly** is a perk for **Premium members / server boosters**.")
        amt, err = CM.claim_weekly(career)
        if err:
            return await ctx.send(err)
        await ctx.send(f"🪙 **+{amt:,} coins** + a **5% coin boost for 7 days**! Balance: **{career['coins']:,}**.")

    @commands.command(name="monthly", help="[Premium/Booster] Monthly coins + title.\nUsage: monthly")
    async def monthly(self, ctx):
        if not _can_use_career(ctx):
            return await ctx.send(_CAREER_SOON)
        career = CM.get_career(ctx.author.id)
        if not career:
            return await ctx.send("❌ Start a career first: `cv start_career`.")
        if not _is_premium(ctx):
            return await ctx.send("🔒 **Monthly** is a perk for **Premium members / server boosters**.")
        amt, err = CM.claim_monthly(career)
        if err:
            return await ctx.send(err)
        await ctx.send(f"🪙 **+{amt:,} coins** and the **[Patron]** profile title unlocked! Balance: **{career['coins']:,}**.")

    @commands.command(name="balance", aliases=["bal", "coins"], help="Check your coin balance.\nUsage: balance")
    async def balance(self, ctx):
        if not _can_use_career(ctx):
            return await ctx.send(_CAREER_SOON)
        career = CM.get_career(ctx.author.id)
        if not career:
            return await ctx.send("❌ Start a career first: `cv start_career`.")
        await ctx.send(f"🪙 **{career.get('username', ctx.author.display_name)}** — **{career['coins']:,} coins**  ·  OVR {career['ovr']} ({career['tier']})")

    @commands.command(name="rename", aliases=["setname"],
                      help=f"Rename your career player.\nUsage: rename <new name>  (costs coins)")
    async def rename(self, ctx, *, new_name: str = None):
        if not _can_use_career(ctx):
            return await ctx.send(_CAREER_SOON)
        career = CM.get_career(ctx.author.id)
        if not career:
            return await ctx.send("❌ Start a career first: `cv start_career`.")
        cost = 0 if ctx.author.id in OWNER_IDS else CM.RENAME_COST
        if not new_name:
            return await ctx.send(f"✏️ Usage: `cv rename <new name>` (2–16 chars) — costs **{cost}** 🪙.")
        name = " ".join(str(new_name).split()).strip()[:16]
        if len(name) < 2:
            return await ctx.send("❌ Name must be **2–16** characters.")
        if name == career.get("username"):
            return await ctx.send("❌ That's already your name.")
        if career["coins"] < cost:
            return await ctx.send(f"❌ Renaming costs **{cost}** 🪙 — you have {career['coins']:,}.")
        old = career.get("username", "?")
        career["coins"] -= cost
        career["username"] = name
        CM.async_save_career(career)
        await ctx.send(f"✏️ **{old}** is now **{name}**!" + (f"  (−{cost} 🪙 · balance {career['coins']:,})" if cost else ""))

    @commands.command(name="upgrade", aliases=["ug", "train"],
                      help="Spend coins to raise an attribute.\nUsage: upgrade <attribute> [amount]  (cv upgrade with no args lists them)")
    async def upgrade(self, ctx, attribute: str = None, amount: int = 1):
        if not _can_use_career(ctx):
            return await ctx.send(_CAREER_SOON)
        career = CM.get_career(ctx.author.id)
        if not career:
            return await ctx.send("❌ Start a career first: `cv start_career`.")
        GROUP_ICON = {"batting": "🏏", "bowling": "🎳", "fielding": "🧤", "physical": "🫀"}

        def ICON_FOR(key):
            lbl, grp, _ = CM.ATTR_INFO.get(key, (key.title(), "physical", ""))
            return f"{GROUP_ICON.get(grp, '•')} {lbl.upper()}"

        ICON = {k: ICON_FOR(k) for k in CM.ATTRS}
        # Names may be abbreviated - ten attributes is a lot to type in full.
        resolved = _career_attrs.resolve(attribute) if attribute else None
        # Menu (no attribute, or one we could not resolve)
        if not resolved:
            a = career["attributes"]
            coins = career["coins"]
            e = discord.Embed(
                title=f"🏋️ Training Ground — {career.get('username', ctx.author.display_name)}",
                description=(f"**OVR {career['ovr']}**  ·  {career['tier']}  ·  🪙 **{coins:,}** coins\n"
                             f"Raise an attribute with `cv upgrade <attribute> [amount]`."),
                color=_tier_embed_color(career["tier"]))
            if attribute:
                e.description += f"\n-# ❓ No attribute matched `{attribute}`."
            # Grouped: ten separate fields would be a wall, four is readable.
            for grp, keys in _career_attrs.by_group().items():
                if not keys:
                    continue
                rows = []
                for k in keys:
                    v = a.get(k, 0)
                    if v >= 99:
                        tail = "**MAXED**"
                    else:
                        cost = CM.upgrade_cost(v)
                        tail = (f"+1 = **{cost:,}** 🪙" if coins >= cost
                                else f"+1 = {cost:,} 🪙 *(need {cost - coins:,})*")
                    rows.append(f"`{_attr_bar(v, 10)}` **{v:>2}** · {CM.ATTR_INFO[k][0]} — {tail}")
                e.add_field(name=f"{GROUP_ICON.get(grp, '•')} {grp.upper()}",
                            value="\n".join(rows), inline=False)
            e.add_field(name="Derived",
                        value=(f"Batting **{CM.bat_skill(a)}** · Bowling **{CM.bowl_skill(a)}** · "
                               f"Fielding **{CM.field_skill(a)}**\n"
                               f"-# Fielding is used by catches and run-outs, not by the match engine."),
                        inline=False)
            nt_name, nt_min = CM.next_tier_info(career["ovr"])
            if nt_name:
                e.set_footer(text=f"Next tier: {nt_name} at OVR {nt_min}  (+{nt_min - career['ovr']} to go)")
            else:
                e.set_footer(text="💎 Diamond — the summit. Keep pushing toward a 99 OVR.")
            return await ctx.send(embed=e)

        # Buy
        attribute = resolved
        amount = max(1, min(amount, 30))
        old_ovr, old_tier = career["ovr"], career["tier"]
        bought, spent, msg = CM.upgrade_attribute(career, attribute, amount)
        if bought == 0:
            return await ctx.send(f"❌ {msg}")
        v = career["attributes"][attribute]
        e = discord.Embed(
            title=f"💪 {ICON.get(attribute, attribute.upper())}  +{bought}",
            description=(f"`{_attr_bar(v)}`  **{v}**\n\n"
                         f"Spent **{spent:,}** 🪙  ·  OVR **{old_ovr} → {career['ovr']}**\n"
                         f"Balance: **{career['coins']:,}** 🪙"),
            color=_tier_embed_color(career["tier"]))
        if career["tier"] != old_tier:
            e.add_field(name="🏅 TIER UP!", value=f"**{old_tier} → {career['tier']}!**", inline=False)
            role, note = await _sync_tier_role(ctx.guild, ctx.author, career)
            if role:
                e.add_field(name="🎖️ Role Awarded", value=f"You've been given the {role.mention} role!", inline=False)
            elif note:
                e.add_field(name="⚠️ Role not assigned", value=note, inline=False)
        else:
            nt_name, nt_min = CM.next_tier_info(career["ovr"])
            if nt_name:
                e.set_footer(text=f"Next tier: {nt_name} at OVR {nt_min}  (+{nt_min - career['ovr']} to go)")
        await ctx.send(embed=e)

    @commands.command(name="delete_career", aliases=["delcareer", "resetcareer"], help="[DEV] Wipe a user's career.\nUsage: delete_career [@user]")
    async def delete_career(self, ctx, member: discord.Member = None):
        if not _can_use_career(ctx):
            return await ctx.send(_CAREER_SOON)
        target = member or ctx.author
        # Careers are global, so a server admin's power stops at their own server:
        # wiping someone else's career is for the bot owner / authorised admins only.
        if target.id != ctx.author.id and not _is_career_staff(ctx):
            return await ctx.send("❌ Only the bot owner or an authorised admin can wipe another player's career.")
        if not CM.get_career(target.id):
            return await ctx.send(f"❌ {target.display_name} has no career to delete.")
        ok = await asyncio.to_thread(CM.delete_career, target.id)
        await ctx.send(f"🗑️ Wiped **{target.display_name}**'s career — they can `cv start_career` fresh."
                       if ok else "❌ Delete failed (see logs).")

    @commands.command(name="grant_premium", aliases=["givepremium", "setpremium"],
                      help="[ADMIN] Grant career premium (weekly/monthly access).\nUsage: grant_premium @user [days=30]  (days=0 revokes)")
    async def grant_premium(self, ctx, member: discord.Member = None, days: int = 30):
        if not _can_use_career(ctx):
            return await ctx.send(_CAREER_SOON)
        # Not plain server admins: premium pays global coins (weekly/monthly), so any
        # admin of any server could otherwise mint it for themselves.
        if not _is_career_staff(ctx):
            return await ctx.send("❌ Bot owner or authorised admin only.")
        if member is None:
            return await ctx.send("Usage: `cv grant_premium @user [days]` — days=0 to revoke.")
        career = CM.get_career(member.id)
        if not career:
            return await ctx.send(f"❌ {member.display_name} has no career yet (they must `cv start_career`).")
        days = max(0, min(int(days), 3650))
        CM.grant_premium(career, days)
        if days <= 0:
            return await ctx.send(f"🔓 Premium **revoked** for **{career.get('username', member.display_name)}**.")
        total_days = CM.premium_remaining(career) // 86400
        await ctx.send(
            f"⭐ **Premium granted** to {member.mention} (**+{days} days**, ~{total_days}d total remaining).\n"
            f"They can now claim `cv weekly` & `cv monthly`.")

    @commands.command(name="season", aliases=["mycareer", "seasonstats"],
                      help="Your season: club, contract, form and season stats.\nUsage: season")
    async def season_cmd(self, ctx):
        if not _can_use_career(ctx):
            return await ctx.send(_CAREER_SOON)
        if career_season is None:
            return await ctx.send("❌ Seasons are not available.")
        career = self._career_or_none(ctx)
        if not career:
            return await ctx.send("❌ You have no career yet — `cv start_career`.")
        career_season.ensure(career)
        ss = career["season_stats"]
        lvl = career_season.current_level(career)
        played = ss.get("played", 0)
        rep = career_season.story_rating(career)

        e = discord.Embed(
            title=f"📅 Season {career['season_no']} — {career.get('username','')}",
            description=(f"🏆 **{lvl['tournament']}**  ·  {lvl.get('format','')}  ·  "
                         f"playing for **{career_season.squad_name(career)}**\n"
                         "*The pathway is its own storyline — reputation is separate from your "
                         "career OVR, and the coins you earn here upgrade the real career.*"),
            color=_tier_embed_color(career.get("tier", "Bronze")))
        e.add_field(name="Reputation",
                    value=f"**{rep}** (career OVR {career.get('ovr', 60)})", inline=True)
        e.add_field(name="Age", value=f"**{career_season.story_age(career)}**", inline=True)
        e.add_field(name="Match fee",
                    value=f"**{career_season.match_fee(career)}** 🪙", inline=True)
        retainer = career_season.contract_retainer(career)
        if retainer:
            e.add_field(name="Central contract",
                        value=f"Grade **{lvl.get('contract_grade')}** · {retainer:,} 🪙/season",
                        inline=True)
        idx = career_season.level_index(lvl["id"])
        nxt = (career_season.levels()[idx + 1] if idx + 1 < len(career_season.levels()) else None)
        if nxt:
            gap = max(0, nxt.get("min_rep", 0) - rep)
            e.add_field(name="Next step",
                        value=(f"**{nxt['tournament']}**\n"
                               + ("reputation is there — now deliver a season"
                                  if gap == 0 else f"needs **{gap}** more reputation")),
                        inline=True)
        e.add_field(name="Fixtures",
                    value=f"**{played}**/{career_season.season_length(career)}", inline=True)
        e.add_field(name="Won", value=f"**{ss.get('won', 0)}**", inline=True)
        sr = (ss.get("runs", 0) / ss["balls"] * 100) if ss.get("balls") else 0.0
        e.add_field(name="Batting",
                    value=f"**{ss.get('runs',0)}** runs · HS **{ss.get('hs',0)}** · SR **{sr:.1f}**\n"
                          f"{ss.get('fifties',0)}x50  {ss.get('hundreds',0)}x100", inline=False)
        e.add_field(name="Bowling",
                    value=f"**{ss.get('wickets',0)}** wickets · best **{ss.get('best_w',0)}**", inline=True)
        e.add_field(name="Wages earned", value=f"**{ss.get('wages',0):,}** 🪙", inline=True)
        if career.get("trophies"):
            last = career["trophies"][-4:]
            e.add_field(name="🏆 Trophies",
                        value="\n".join(f"S{t['season']} · {t['name']}" for t in last), inline=False)
        if career.get("retired"):
            e.set_footer(text="This career is retired.")
        await ctx.send(embed=e)

    @commands.command(name="play", aliases=["fixture", "nextmatch", "playmatch"],
                      help="Play your next season fixture (solo, vs an AI club).\nUsage: play")
    async def play_cmd(self, ctx):
        if not _can_use_career(ctx):
            return await ctx.send(_CAREER_SOON)
        if career_season is None:
            return await ctx.send("❌ Seasons are not available.")
        career = self._career_or_none(ctx)
        if not career:
            return await ctx.send("❌ You have no career yet — `cv start_career`.")
        if not career.get("debut_done"):
            return await ctx.send("❌ Pass your `cv debut` before playing for a club.")
        if career.get("retired"):
            return await ctx.send("🕰️ This career is retired.")

        career_season.ensure(career)
        fixture = career_season.next_fixture(career)
        if not fixture:
            lvl = career_season.current_level(career)
            return await ctx.send(
                f"🏁 Your **{lvl['tournament']}** season is done — `cv season` for the summary. "
                f"The selectors have already had their say.")
        if career_condition is not None and career_condition.is_injured(career):
            inj = career_condition.injury_label(career)
            await ctx.send(f"🩹 Playing through a **{inj}** — you'll be below your best. `cv rest` to recover.")
        await start_season_match(ctx.channel, ctx.author, career, fixture)

    @commands.command(name="schedule", aliases=["fixtures"],
                      help="Your season's fixture list.\nUsage: schedule")
    async def schedule_cmd(self, ctx):
        if not _can_use_career(ctx):
            return await ctx.send(_CAREER_SOON)
        if career_season is None:
            return await ctx.send("❌ Seasons are not available.")
        career = self._career_or_none(ctx)
        if not career:
            return await ctx.send("❌ You have no career yet — `cv start_career`.")
        career_season.ensure(career)
        sched = career_season.fixtures(career)
        played = career["season_stats"].get("played", 0)
        hist = {h.get("o"): h for h in career.get("history", []) if h.get("s") == career["season_no"]}

        rows = []
        for f in sched:
            if f["round"] <= played:
                h = hist.get(f["opponent"][:24])
                mark = ("✅ won" if h and h.get("won") else "❌ lost") if h else "· played"
            elif f["round"] == played + 1:
                mark = "▶️ next"
            else:
                mark = "· to play"
            rows.append(f"`{f['round']:>2}` **{f['opponent']:<20}** rated {f['strength']:>2}  {mark}")
        lvl = career_season.current_level(career)
        e = discord.Embed(
            title=f"📅 {lvl['tournament']} — Season {career['season_no']} "
                  f"({career_season.squad_name(career)})",
            description="\n".join(rows),
            color=_tier_embed_color(career.get("tier", "Bronze")))
        e.set_footer(text=f"{played}/{len(sched)} played · cv play to start the next one")
        await ctx.send(embed=e)

    @commands.command(name="chelp", aliases=["career", "careerhelp", "cguide", "howto"],
                      help="Everything Career Mode can do, grouped.\nUsage: chelp [section]")
    async def chelp_cmd(self, ctx, section: str = None):
        if not _can_use_career(ctx):
            return await ctx.send(_CAREER_SOON)

        SECTIONS = {
            "start": ("🌱 Getting started", [
                ("cv start_career", "Create your player — pick a bowling type and batting mindset"),
                ("cv debut", "Your academy trial. Pass it before anything else unlocks"),
                ("cv profile", "Your player card"),
                ("cv stats", "Lifetime batting, bowling and fielding numbers"),
                ("cv daily", "Daily coins (build a streak)"),
                ("cv quests", "Today's 3 quests and their rewards"),
            ]),
            "career": ("🏋️ Your player (the core career)", [
                ("cv upgrade", "List all 10 attributes and what the next point costs"),
                ("cv upgrade <attr> [n]", "Spend coins. Names can be shortened: `tech`, `var`, `catch`"),
                ("cv fitness", "Form, fitness, injuries and your current rating effect"),
                ("cv rest", "Take a day off to recover fitness and heal an injury"),
                ("cv balance", "Coins"),
                ("cv rename", "Change your player's name (costs coins)"),
            ]),
            "clubs": ("🏟️ Club cricket (contracts & wages)", [
                ("cv clubs", "Clubs willing to sign you, by club standing"),
                ("cv sign <club_id>", "Sign a contract"),
                ("cv offers", "Contract offers after a club season"),
                ("cv clubseason", "Your club, wage, contract and club season so far"),
                ("—", "**Your club pays you for normal `cv cm` matches.** "
                      "There are no separate club fixtures — sign a club, then go play with people."),
            ]),
            "pathway": ("🪜 The pathway (single-player storyline)", [
                ("cv ladder", "The whole path: club → Ranji → IPL → India → World Cup"),
                ("cv play", "Play your next fixture, solo against an AI side"),
                ("cv schedule", "This tournament's fixture list"),
                ("cv season", "Tournament, reputation, match fee, what the next level wants"),
                ("cv history", "Your recent matches"),
                ("cv retire", "End the career and get your legacy card"),
                ("—", "You are **selected, not signed**. Play well and selectors move you up; "
                      "fail and you're dropped a level."),
            ]),
            "matches": ("🏏 Playing with people", [
                ("cv cm [overs]", "Create a club-match lobby (this is what your club wage pays for)"),
                ("cv joinmatch / leavematch", "Join or leave the lobby"),
                ("cv lobby", "Show the lobby and the two sides"),
                ("cv addbot", "Fill a slot with a bot"),
                ("cv swap <a> <b>", "Re-order the roster (slot 1 each side is captain)"),
                ("cv sm", "Start the match"),
                ("cv fielding on|off", "Catches and run-outs (needs 3+ a side)"),
                ("cv scenario", "Solo practice challenges"),
            ]),
        }

        key = (section or "").lower().strip()
        alias = {"club": "clubs", "path": "pathway", "ladder": "pathway",
                 "core": "career", "player": "career", "match": "matches",
                 "pvp": "matches", "begin": "start"}
        key = alias.get(key, key)

        if key in SECTIONS:
            title, rows = SECTIONS[key]
            e = discord.Embed(title=f"{title}", color=discord.Color.blurple(),
                              description="\n".join(
                                  (f"**`{c}`** — {d}" if c != "—" else f"-# {d}") for c, d in rows))
            return await ctx.send(embed=e)

        e = discord.Embed(
            title="🏏 Career Mode — Help",
            description=("Three separate systems. Coins are the only thing that crosses between them.\n"
                         "-# `cv chelp <section>` for detail — start · career · clubs · pathway · matches"),
            color=discord.Color.blurple())
        e.add_field(name="🌱 start",
                    value="`cv start_career` · `cv debut` · `cv profile` · `cv daily`", inline=False)
        e.add_field(name="🏋️ career — your player's ratings",
                    value="`cv upgrade` · `cv fitness` · `cv rest`\n"
                          "-# 10 attributes: batting, bowling, fielding, physical", inline=False)
        e.add_field(name="🏟️ clubs — contracts & wages",
                    value="`cv clubs` · `cv sign <id>` · `cv offers` · `cv clubseason`\n"
                          "-# Your club pays you for normal `cv cm` matches", inline=False)
        e.add_field(name="🪜 pathway — the storyline",
                    value="`cv ladder` · `cv play` · `cv schedule` · `cv season`\n"
                          "-# Solo fixtures. Selected, not signed", inline=False)
        e.add_field(name="🏏 matches — with other people",
                    value="`cv cm` · `cv joinmatch` · `cv sm` · `cv fielding`", inline=False)
        if ctx.author.id in OWNER_IDS:
            e.add_field(name="🔧 owner",
                        value="`cv allratings [min_ovr]` · `cv grant_premium` · `cv delete_career`",
                        inline=False)
        await ctx.send(embed=e)

    # ---------------- CLUB CAREER (separate from the pathway) ----------------
    @commands.command(name="clubs", aliases=["clublist"],
                      help="Clubs willing to sign you.\nUsage: clubs")
    async def clubs_cmd(self, ctx):
        if not _can_use_career(ctx):
            return await ctx.send(_CAREER_SOON)
        if career_clubs is None:
            return await ctx.send("❌ Club cricket is not available.")
        career = self._career_or_none(ctx)
        if not career:
            return await ctx.send("❌ You have no career yet — `cv start_career`.")
        career_clubs.ensure(career)
        st = career_clubs.standing(career)
        cur = career_clubs.current_club(career)
        rows = []
        for c in career_clubs.clubs():
            ok = "✅" if c["min_ovr"] <= st else "🔒"
            here = " ← **your club**" if cur == c["name"] else ""
            rows.append(f"{ok} `{c['id']:<11}` **{c['name']}** · {c['tier']} · "
                        f"needs {c['min_ovr']} · {c['wage']} 🪙/match{here}")
        e = discord.Embed(title="🏟️ Club Cricket", description="\n".join(rows),
                          color=_tier_embed_color(career.get("tier", "Bronze")))
        e.set_footer(text=f"Club standing {st} · separate from your pathway reputation "
                          f"and your career OVR · cv sign <club_id>")
        await ctx.send(embed=e)

    @commands.command(name="sign", help="Sign a club contract.\nUsage: sign <club_id>")
    async def sign_cmd(self, ctx, club_id: str = None):
        if not _can_use_career(ctx):
            return await ctx.send(_CAREER_SOON)
        if career_clubs is None:
            return await ctx.send("❌ Club cricket is not available.")
        career = self._career_or_none(ctx)
        if not career:
            return await ctx.send("❌ You have no career yet — `cv start_career`.")
        if not club_id:
            return await ctx.send("Usage: `cv sign <club_id>` — see `cv clubs` or `cv offers`.")
        offer = next((o for o in (career.get("club_career", {}).get("offers") or [])
                      if o["club_id"] == club_id.lower()), None)
        contract, err = career_clubs.sign(career, club_id.lower())
        if err:
            return await ctx.send(f"❌ {err}")
        if offer:
            contract["wage"] = offer["wage"]        # honour the offered terms
        CM.async_save_career(career)
        await ctx.send(f"✍️ **Signed for {contract['club']}** — **{contract['wage']}** 🪙 per match, "
                       f"{contract['matches_left']} matches. `cv cm` to turn out for them.")

    @commands.command(name="offers", aliases=["contracts"],
                      help="Club contract offers.\nUsage: offers")
    async def offers_cmd(self, ctx):
        if not _can_use_career(ctx):
            return await ctx.send(_CAREER_SOON)
        if career_clubs is None:
            return await ctx.send("❌ Club cricket is not available.")
        career = self._career_or_none(ctx)
        if not career:
            return await ctx.send("❌ You have no career yet — `cv start_career`.")
        career_clubs.ensure(career)
        offers = career["club_career"].get("offers") or []
        if not offers:
            return await ctx.send("📭 No club offers right now. Finish a club season to attract "
                                  "them, or `cv clubs` to sign as a free agent.")
        rows = [f"`{o['club_id']:<11}` **{o['club']}** · {o['tier']} · "
                f"**{o['wage']}** 🪙/match · {o['matches']} matches" for o in offers]
        e = discord.Embed(title="📨 Club Offers", description="\n".join(rows),
                          color=discord.Color.gold())
        e.set_footer(text="Accept with: cv sign <club_id>")
        await ctx.send(embed=e)

    @commands.command(name="clubseason", aliases=["myclub", "contract"],
                      help="Your club season and contract.\nUsage: clubseason")
    async def clubseason_cmd(self, ctx):
        if not _can_use_career(ctx):
            return await ctx.send(_CAREER_SOON)
        if career_clubs is None:
            return await ctx.send("❌ Club cricket is not available.")
        career = self._career_or_none(ctx)
        if not career:
            return await ctx.send("❌ You have no career yet — `cv start_career`.")
        career_clubs.ensure(career)
        cc = career["club_career"]
        ss = cc["season"]
        c = cc.get("contract")
        e = discord.Embed(
            title=f"🏟️ Club Season {cc['season_no']} — {career.get('username','')}",
            description=("*Club cricket is its own system: club standing is separate from "
                         "pathway reputation and from your career OVR. Only the coins cross over.*"),
            color=_tier_embed_color(career.get("tier", "Bronze")))
        e.add_field(name="Club", value=f"**{c['club']}**" if c else "*free agent*", inline=True)
        e.add_field(name="Standing", value=f"**{career_clubs.standing(career)}**", inline=True)
        e.add_field(name="Wage", value=f"**{c['wage']}** 🪙/match" if c else "—", inline=True)
        if c:
            e.add_field(name="Contract", value=f"**{c.get('matches_left',0)}** match(es) left", inline=True)
        e.add_field(name="Fixtures",
                    value=f"**{ss.get('played',0)}**/{career_clubs.SEASON_FIXTURES}", inline=True)
        e.add_field(name="Won", value=f"**{ss.get('won',0)}**", inline=True)
        sr = (ss.get("runs", 0) / ss["balls"] * 100) if ss.get("balls") else 0.0
        e.add_field(name="Batting",
                    value=f"**{ss.get('runs',0)}** runs · HS **{ss.get('hs',0)}** · SR **{sr:.1f}**",
                    inline=False)
        e.add_field(name="Bowling", value=f"**{ss.get('wickets',0)}** wickets", inline=True)
        e.add_field(name="Wages earned", value=f"**{ss.get('wages',0):,}** 🪙", inline=True)
        await ctx.send(embed=e)

    @commands.command(name="ladder", aliases=["pathway", "levels"],
                      help="The selection pathway and where you are on it.\nUsage: ladder")
    async def ladder_cmd(self, ctx):
        if not _can_use_career(ctx):
            return await ctx.send(_CAREER_SOON)
        if career_season is None:
            return await ctx.send("❌ Seasons are not available.")
        career = self._career_or_none(ctx)
        if not career:
            return await ctx.send("❌ You have no career yet — `cv start_career`.")
        career_season.ensure(career)
        rep = career_season.story_rating(career)
        here = career_season.current_level(career)

        rows = []
        for lvl in career_season.levels():
            if lvl["id"] == here["id"]:
                mark = "🟢 **YOU ARE HERE**"
            elif rep >= lvl.get("min_rep", 0):
                mark = "· in reach"
            else:
                mark = f"🔒 needs {lvl['min_rep']} rep"
            rows.append(f"**{lvl['tournament']}** · {lvl.get('format','')} · "
                        f"{lvl.get('match_fee',0)} 🪙/match — {mark}")
        e = discord.Embed(title="🪜 The Pathway", description="\n".join(rows),
                          color=_tier_embed_color(career.get("tier", "Bronze")))
        e.set_footer(text=f"Reputation {rep} · you are SELECTED, not signed — "
                          f"play well and the selectors move you up.")
        await ctx.send(embed=e)

    @commands.command(name="history", aliases=["matches", "log"],
                      help="Your recent matches.\nUsage: history [count=10]")
    async def history_cmd(self, ctx, count: int = 10):
        if not _can_use_career(ctx):
            return await ctx.send(_CAREER_SOON)
        if career_season is None:
            return await ctx.send("❌ Seasons are not available.")
        career = self._career_or_none(ctx)
        if not career:
            return await ctx.send("❌ You have no career yet — `cv start_career`.")
        career_season.ensure(career)
        hist = career.get("history") or []
        if not hist:
            return await ctx.send("📭 No matches logged yet.")
        count = max(1, min(25, count))
        rows = [f"{'S':>2} {'OPPONENT':<18}{'RUNS':>6}{'WKTS':>6}  RES"]
        for h in hist[-count:][::-1]:
            res = "W" if h.get("won") else "L"
            rows.append(f"{h.get('s',1):>2} {str(h.get('o',''))[:17]:<18}"
                        f"{h.get('r',0):>3} ({h.get('b',0):>2}){h.get('w',0):>6}  {res}")
        await ctx.send("```" + "\n".join(rows) + "```")

    @commands.command(name="retire", help="End your career and get your legacy card.\nUsage: retire confirm")
    async def retire_cmd(self, ctx, confirm: str = None):
        if not _can_use_career(ctx):
            return await ctx.send(_CAREER_SOON)
        if career_season is None:
            return await ctx.send("❌ Seasons are not available.")
        career = self._career_or_none(ctx)
        if not career:
            return await ctx.send("❌ You have no career yet — `cv start_career`.")
        if career.get("retired"):
            return await ctx.send("🕰️ Already retired.")
        if str(confirm).lower() != "confirm":
            return await ctx.send(
                f"⚠️ Retiring **{career.get('username','')}** ends the career for good — "
                f"your record is kept, but you stop playing.\nRun `cv retire confirm` to go through with it.")
        leg = career_season.retire(career)
        CM.async_save_career(career)
        e = discord.Embed(title=f"🕰️ {leg['name']} has retired",
                          color=_tier_embed_color(leg["tier"]))
        e.add_field(name="Seasons", value=str(leg["seasons"]), inline=True)
        e.add_field(name="Peak reputation", value=str(leg["peak_rating"]), inline=True)
        e.add_field(name="Highest level", value=leg["peak_tournament"], inline=True)
        e.add_field(name="Age", value=str(leg["age"]), inline=True)
        e.add_field(name="Runs", value=f"{leg['runs']:,} (HS {leg['hs']})", inline=True)
        e.add_field(name="Wickets", value=str(leg["wickets"]), inline=True)
        e.add_field(name="Average",
                    value=f"{leg['avg']:.1f}" if leg["avg"] else "—", inline=True)
        if leg["trophies"]:
            e.add_field(name="🏆 Honours",
                        value="\n".join(f"S{t['season']} · {t['name']}" for t in leg["trophies"][:8]),
                        inline=False)
        if leg["tournaments"]:
            e.add_field(name="Played in", value=", ".join(leg["tournaments"]), inline=False)
        await ctx.send(embed=e)

    @commands.command(name="fitness", aliases=["form", "condition", "fit"],
                      help="Your form, fitness and any injury.\nUsage: fitness [@user]")
    async def fitness_cmd(self, ctx, member: discord.Member = None):
        if not _can_use_career(ctx):
            return await ctx.send(_CAREER_SOON)
        if career_condition is None:
            return await ctx.send("❌ Condition tracking is not available.")
        target = member or ctx.author
        career = CM.get_career(target.id)
        if not career:
            return await ctx.send(f"❌ {target.display_name} has no career yet.")

        s = career_condition.summary(career)
        e = discord.Embed(title=f"🩺 {career.get('username','')} — Condition",
                          color=_tier_embed_color(career.get("tier", "Bronze")))
        e.add_field(name="Form", value=f"**{s['form']}**/100  {s['form_arrow']}", inline=True)
        e.add_field(name="Fitness", value=f"**{s['fitness']}**/100", inline=True)
        mod = s["modifier"]
        e.add_field(name="Rating effect",
                    value=f"**{mod:+.2f}** to bat & bowl" if mod else "none", inline=True)
        e.add_field(name="Fitness bar", value=f"`{_attr_bar(s['fitness'], 16)}`", inline=False)
        if s["recent"]:
            e.add_field(name="Last innings (form score)",
                        value="`" + "  ".join(str(x) for x in s["recent"]) + "`", inline=False)
        if s["injury"]:
            e.add_field(name="🩹 Injury", value=f"**{s['injury']}**", inline=False)
            e.set_footer(text="Injured players still play, at reduced ratings. cv rest to recover.")
        else:
            e.set_footer(text=f"{s['matches_since_rest']} match(es) since your last rest · cv rest")
        await ctx.send(embed=e)

    @commands.command(name="fielding", aliases=["catching"],
                      help="Turn catching/run-outs on or off for the match in this channel.\n"
                           "Usage: fielding on|off")
    async def fielding_cmd(self, ctx, state: str = None):
        if not _can_use_career(ctx):
            return await ctx.send(_CAREER_SOON)
        if career_fielding is None:
            return await ctx.send("❌ Fielding is not available.")
        match = active_games.get(ctx.channel.id)
        if not match or not _is_career_match(match):
            return await ctx.send("❌ No career match running in this channel.")
        if getattr(match, "current_innings", None) is not None:
            return await ctx.send("❌ Fielding can only be changed before the first ball.")

        if state is None:
            on = career_fielding.is_enabled(match)
            lists = "  ·  ".join(f"**{t}**: {', '.join(n)}"
                                 for t, n in (getattr(match, "fielders", {}) or {}).items())
            return await ctx.send(f"🧤 Fielding is **{'ON' if on else 'OFF'}**."
                                  + (f"\n{lists}" if on and lists else "")
                                  + "\nUse `cv fielding on` / `cv fielding off`.")

        want = str(state).lower() in ("on", "true", "1", "yes", "enable")
        on, why = career_fielding.setup(match, want)
        if want and not on:
            return await ctx.send(f"❌ Can't enable fielding — {why}.")
        if not on:
            return await ctx.send("🧤 Fielding **off** — catches and run-outs resolve automatically.")
        lists = "  ·  ".join(f"**{t}**: {', '.join(n)}"
                             for t, n in (getattr(match, "fielders", {}) or {}).items())
        await ctx.send(f"🧤 Fielding **ON** — {lists}")

    @commands.command(name="rest", help="Take a day off to recover fitness.\nUsage: rest")
    async def rest_cmd(self, ctx):
        if not _can_use_career(ctx):
            return await ctx.send(_CAREER_SOON)
        if career_condition is None:
            return await ctx.send("❌ Condition tracking is not available.")
        career = CM.get_career(ctx.author.id)
        if not career:
            return await ctx.send("❌ You have no career yet — `cv start_career`.")
        wait = career_condition.rest_cooldown_left(career)
        if wait > 0:
            h, m = divmod(wait // 60, 60)
            return await ctx.send(f"😴 You've already had a rest day — you can rest again in **{h}h {m}m**.")
        before = career_condition.fitness(career)
        after = career_condition.rest(career)
        CM.async_save_career(career)
        inj = career_condition.injury_label(career)
        msg = f"😴 **Rested.** Fitness **{before} → {after}**."
        if inj:
            msg += f"  Still carrying a **{inj}**."
        elif before < after:
            msg += "  Fully recovered." if after >= 100 else ""
        await ctx.send(msg)

    @commands.command(name="allratings", aliases=["allcareers", "careerlist", "ratingsdump"],
                      help="[OWNER] Every career and its current ratings.\nUsage: allratings [min_ovr]")
    async def all_ratings(self, ctx, min_ovr: int = 0):
        """Owner-only audit of every career on the bot.

        Reads the whole `careers` collection (not the cache) so it is accurate
        even for careers created since the last restart. Posts a ranked table in
        chunks plus a CSV of the full data - the table is for reading, the CSV is
        for balancing the economy in a spreadsheet.
        """
        if ctx.author.id not in OWNER_IDS:
            return await ctx.send("❌ Owner-only command.")
        if not _CAREER_OK:
            return await ctx.send("❌ Career module is not loaded.")

        try:
            careers = CM.all_careers()
        except Exception as e:
            return await ctx.send(f"❌ Could not read careers: `{e}`")
        if not careers:
            return await ctx.send("📭 No careers exist yet.")

        careers = [c for c in careers if int(c.get("ovr", 0)) >= min_ovr]
        careers.sort(key=lambda c: (-int(c.get("ovr", 0)), -int(c.get("coins", 0))))

        def who(uid):
            u = self.bot.get_user(int(uid)) if str(uid).isdigit() else None
            return (u.name if u else str(uid))[:16]

        header = (f"{'#':>3} {'PLAYER':<17}{'USER':<17}{'OVR':>4} {'TIER':<9}"
                  f"{'POW':>4}{'CON':>4}{'BWL':>4}{'STA':>4}{'COINS':>9}{'M':>4}")
        lines = [header, "-" * len(header)]
        rows = []
        for i, c in enumerate(careers, 1):
            a = c.get("attributes", {})
            bat = (c.get("stats") or {}).get("bat", {})
            uname = who(c.get("_id", "?"))
            lines.append(
                f"{i:>3} {str(c.get('username', '?'))[:16]:<17}{uname:<17}"
                f"{int(c.get('ovr', 0)):>4} {str(c.get('tier', '?')):<9}"
                f"{int(a.get('power', 0)):>4}{int(a.get('control', 0)):>4}"
                f"{int(a.get('bowling', 0)):>4}{int(a.get('stamina', 0)):>4}"
                f"{int(c.get('coins', 0)):>9,}{int(bat.get('matches', 0)):>4}")
            rows.append([i, c.get("username", ""), c.get("_id", ""), c.get("ovr", 0),
                         c.get("tier", ""), a.get("power", 0), a.get("control", 0),
                         a.get("bowling", 0), a.get("stamina", 0), c.get("coins", 0),
                         bat.get("matches", 0), bat.get("runs", 0),
                         (c.get("stats") or {}).get("bowl", {}).get("wickets", 0),
                         int(bool(c.get("debut_done")))])

        tiers = {}
        for c in careers:
            tiers[c.get("tier", "?")] = tiers.get(c.get("tier", "?"), 0) + 1
        avg = sum(int(c.get("ovr", 0)) for c in careers) / len(careers)
        coins = sum(int(c.get("coins", 0)) for c in careers)
        summary = (f"**{len(careers)} careers** · avg OVR **{avg:.1f}** · total coins **{coins:,}**\n"
                   + " · ".join(f"{k} {v}" for k, v in sorted(tiers.items(), key=lambda kv: -kv[1])))

        # Chunk into messages that stay under Discord's 2000-char limit
        buf, sent = [], 0
        for line in lines:
            if sum(len(x) + 1 for x in buf) + len(line) > 1900:
                await ctx.send(f"```{chr(10).join(buf)}```")
                sent += 1
                buf = [header, "-" * len(header)]
                if sent >= 8:      # stop flooding; the CSV carries the rest
                    buf = []
                    break
            buf.append(line)
        if buf:
            await ctx.send(f"```{chr(10).join(buf)}```")

        csv_buf = io.StringIO()
        w = csv.writer(csv_buf)
        w.writerow(["rank", "username", "user_id", "ovr", "tier", "power", "control",
                    "bowling", "stamina", "coins", "matches", "runs", "wickets", "debut_done"])
        w.writerows(rows)
        data = io.BytesIO(csv_buf.getvalue().encode("utf-8"))
        await ctx.send(summary, file=discord.File(data, filename="career_ratings.csv"))

    # ===================== CAREER CLUB MATCHES (Phase 4) =====================
    @commands.command(name="create_match", aliases=["creatematch", "cmatch", "hostmatch", "cm"],
                      help="Create a club-match lobby (PvP).\nUsage: create_match [overs]  (alias: cv cm)")
    async def create_match(self, ctx, overs: int = career_match.DEFAULT_OVERS if _CAREER_OK else 5):
        if not _can_use_career(ctx):
            return await ctx.send(_CAREER_SOON)
        career = CM.get_career(ctx.author.id)
        if not career:
            return await ctx.send("❌ Start a career first: `cv start_career`.")
        if not career.get("debut_done"):
            return await ctx.send("❌ Make your debut first: `cv debut`.")
        if is_channel_restricted(str(ctx.channel.id)):
            return await ctx.send("❌ Matches are **disabled** in this channel.")
        if ctx.channel.id in active_games or ctx.channel.id in active_setups:
            return await ctx.send("❌ A match or setup is already running in this channel.")
        if _get_live_lobby(ctx.channel.id):
            return await ctx.send("❌ A club-match lobby already exists here. Use `cv lobby` or `cv cancelmatch`.")
        lobby = career_match.ClubLobby(ctx.channel.id, ctx.author.id, career["username"], overs)
        career_match.LOBBIES[ctx.channel.id] = lobby
        await ctx.send(embed=_lobby_embed(lobby, "🏟️ Club Match — Lobby Open!"))

    @commands.command(name="joinmatch", aliases=["jm", "joinclub", "j", "join"],
                      help="Join the club-match lobby in this channel.\nUsage: joinmatch  (alias: cv j)")
    async def joinmatch(self, ctx):
        if not _can_use_career(ctx):
            return await ctx.send(_CAREER_SOON)
        lobby = _get_live_lobby(ctx.channel.id)
        if not lobby:
            return await ctx.send("❌ No lobby here. Create one with `cv create_match`.")
        if lobby.started:
            return await ctx.send("❌ This match has already started.")
        career = CM.get_career(ctx.author.id)
        if not career or not career.get("debut_done"):
            return await ctx.send("❌ You need a **debuted** career to join. `cv start_career` → `cv debut`.")
        ok, reason = lobby.add(ctx.author.id, career["username"])
        if not ok:
            return await ctx.send("❌ You're already in the lobby." if reason == "already_in"
                                  else "❌ The lobby is full (22 players max).")
        await ctx.send(embed=_lobby_embed(lobby, f"✅ {career['username']} joined the lobby!"))

    @commands.command(name="leavematch", aliases=["leaveclub", "lm", "leave"],
                      help="Leave the club-match lobby.\nUsage: leavematch  (alias: cv lm)")
    async def leavematch(self, ctx):
        if not _can_use_career(ctx):
            return await ctx.send(_CAREER_SOON)
        lobby = _get_live_lobby(ctx.channel.id)
        if not lobby:
            return await ctx.send("❌ No lobby here.")
        if lobby.started:
            return await ctx.send("❌ The match has already started.")
        if ctx.author.id == lobby.host_id:
            # Host leaving cancels the lobby.
            career_match.LOBBIES.pop(ctx.channel.id, None)
            return await ctx.send("🛑 Host left — lobby cancelled.")
        if not lobby.remove(ctx.author.id):
            return await ctx.send("❌ You're not in this lobby.")
        await ctx.send(embed=_lobby_embed(lobby, f"👋 {ctx.author.display_name} left the lobby."))

    @commands.command(name="lobby", aliases=["viewmatch", "mlobby", "l"],
                      help="Show the current club-match lobby.\nUsage: lobby  (alias: cv l)")
    async def lobby_view(self, ctx):
        if not _can_use_career(ctx):
            return await ctx.send(_CAREER_SOON)
        lobby = _get_live_lobby(ctx.channel.id)
        if not lobby:
            return await ctx.send("❌ No lobby here. Create one with `cv create_match`.")
        await ctx.send(embed=_lobby_embed(lobby, "🏟️ Club Match — Lobby"))

    @commands.command(name="addbot", aliases=["addai", "ab", "bot"],
                      help="Add an AI bot (avg of joined players) to the lobby (host).\nUsage: addbot  (alias: cv ab)")
    async def addbot(self, ctx):
        if not _can_use_career(ctx):
            return await ctx.send(_CAREER_SOON)
        lobby = _get_live_lobby(ctx.channel.id)
        if not lobby:
            return await ctx.send("❌ No lobby here. Create one with `cv create_match`.")
        if lobby.started:
            return await ctx.send("❌ The match has already started.")
        is_admin = ctx.author.id in OWNER_IDS or (ctx.guild and ctx.author.guild_permissions.administrator)
        if ctx.author.id != lobby.host_id and not is_admin:
            return await ctx.send("❌ Only the host (or an admin) can add bots.")
        ok, info = lobby.add_bot()
        if not ok:
            return await ctx.send("❌ The lobby is full (22 max)." if info == "full" else f"❌ {info}")
        await ctx.send(embed=_lobby_embed(lobby, f"🤖 **{info}** added (avg of joined players)"))

    @commands.command(name="swap", aliases=["swapplayer", "sw"],
                      help="Swap two players by their lobby number (host).\nUsage: swap <num1> <num2>  (alias: cv sw)")
    async def swap(self, ctx, a: int = None, b: int = None):
        if not _can_use_career(ctx):
            return await ctx.send(_CAREER_SOON)
        lobby = _get_live_lobby(ctx.channel.id)
        if not lobby:
            return await ctx.send("❌ No lobby here. Create one with `cv create_match`.")
        if lobby.started:
            return await ctx.send("❌ The match has already started.")
        is_admin = ctx.author.id in OWNER_IDS or (ctx.guild and ctx.author.guild_permissions.administrator)
        if ctx.author.id != lobby.host_id and not is_admin:
            return await ctx.send("❌ Only the host (or an admin) can swap players.")
        if a is None or b is None:
            return await ctx.send("Usage: `cv swap <num1> <num2>` — numbers are from `cv lobby`. Slot 1 of each team is captain.")
        ok, err = lobby.swap(a, b)
        if not ok:
            return await ctx.send(f"❌ {err}")
        await ctx.send(embed=_lobby_embed(lobby, f"🔁 Swapped #{a} ↔ #{b}"))

    @commands.command(name="cancelmatch", aliases=["endlobby", "cancel"],
                      help="Cancel the club-match lobby (host/admin).\nUsage: cancelmatch  (alias: cv cancel)")
    async def cancelmatch(self, ctx):
        if not _can_use_career(ctx):
            return await ctx.send(_CAREER_SOON)
        lobby = _get_live_lobby(ctx.channel.id)
        if not lobby:
            return await ctx.send("❌ No lobby here.")
        is_admin = ctx.author.id in OWNER_IDS or (ctx.guild and ctx.author.guild_permissions.administrator)
        if ctx.author.id != lobby.host_id and not is_admin:
            return await ctx.send("❌ Only the host (or an admin) can cancel the lobby.")
        career_match.LOBBIES.pop(ctx.channel.id, None)
        await ctx.send("🛑 Club-match lobby cancelled.")

    @commands.command(name="startmatch", aliases=["beginmatch", "sm"],
                      help="Start the club match — locks the teams (host).\nUsage: startmatch  (alias: cv sm)")
    async def startmatch(self, ctx):
        if not _can_use_career(ctx):
            return await ctx.send(_CAREER_SOON)
        lobby = _get_live_lobby(ctx.channel.id)
        if not lobby:
            return await ctx.send("❌ No lobby here. Create one with `cv create_match`.")
        is_admin = ctx.author.id in OWNER_IDS or (ctx.guild and ctx.author.guild_permissions.administrator)
        if ctx.author.id != lobby.host_id and not is_admin:
            return await ctx.send("❌ Only the host (or an admin) can start the match.")
        if not lobby.is_ready() or lobby.per_side() < 2:
            return await ctx.send("❌ Club matches need an **even** number of players, **min 2 per side (4 total)**. Get more to `cv joinmatch` (or `cv addbot`).")
        if lobby.human_count() < 2:
            return await ctx.send("❌ Need at least **2 real players** to start — bots don't count. Get another person to `cv joinmatch`.")
        if not lobby.each_side_has_human():
            return await ctx.send("❌ Each side needs at least **1 real player**. Use `cv swap` to put a human on each team.")
        if is_channel_restricted(str(ctx.channel.id)):
            return await ctx.send("❌ Matches are **disabled** in this channel.")
        if ctx.channel.id in active_games or ctx.channel.id in active_setups:
            return await ctx.send("❌ A match is already running in this channel.")
        lobby.started = True
        career_match.LOBBIES.pop(ctx.channel.id, None)
        await start_club_match(ctx.channel, lobby, ctx.author)
