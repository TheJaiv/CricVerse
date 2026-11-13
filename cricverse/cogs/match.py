"""Playing matches."""
import discord
from discord.ext import commands
import re
import difflib
import asyncio
from core.subscription_manager import (
    check_potential_quota, get_auth_admins, get_all_players, is_channel_restricted,
    apply_server_overrides,
)
from core.owners import ADMIN_DISCORD_ID, OWNER_IDS
from cricverse.state import (
    active_drafts, active_games, active_setups, active_test_matches, bot, setup_states,
)
from cricverse.guards import (
    CONTROL_DENIED, _channel_has_activity, _channel_link, _describe_match, _describe_test,
    _may_control_channel,
)
from cricverse.models.match import (
    _TEST_DIFFICULTY, _TestDifficultyView, _TestFormatView, _apply_order_pins, _match_max_wickets,
    build_test_away_xi, build_test_home_xi,
)
from cricverse.match.flow import handle_innings_end, loop_entire_match_simulation
from cricverse.views.over_hub import (
    _innings_is_over, prompt_bowler_then_hub, prompt_next_batter, prompt_over_pacing_hub,
    run_interactive_delivery_sequence,
)
from cricverse.views.setup import (
    FormatSelectView, MatchSetupState, TossCallView, TossDecisionView, _role_short,
    proceed_to_conditions,
)
from cricverse.slash_match import render_test_embed
from cricverse.test_match import TestSimView, _force_end_channel
from cricverse.players import _batting_order, _player_overall
from cricverse.cogs.base import PrefixCogBase


class MatchCog(PrefixCogBase):

    @commands.command(name="match", aliases=["m"], help="Start a new Cricket Match simulation.\nUsage: match [@opponent]")
    async def match(self, ctx, opponent: discord.Member = None):
        if is_channel_restricted(str(ctx.channel.id)):
            return await ctx.send("❌ Matches are **disabled** in this channel.")
        
        allowed, reason = await asyncio.to_thread(check_potential_quota, str(ctx.author.id), str(ctx.guild.id) if ctx.guild else None, str(ADMIN_DISCORD_ID))
        if not allowed: return await ctx.send(reason)

        if ctx.channel.id in active_games or ctx.channel.id in active_setups:
            return await ctx.send("❌ A match or setup is already in progress. Use `cv endmatch` to cancel it.")
        if opponent and opponent.bot:
            return await ctx.send("❌ Cannot challenge a bot user.")

        state = MatchSetupState(ctx.author, opponent, ctx.author.id, opponent.id if opponent else None)
        active_setups[ctx.channel.id] = ("format_selection", state)
        setup_states[ctx.channel.id] = state
        opp_str = opponent.mention if opponent else "🤖 AI"
        await ctx.send(f"🏏 **Match Setup**\n**Host:** {ctx.author.mention}\n**Opponent:** {opp_str}\n\nStep 1: Select Format below:", view=FormatSelectView(state, ctx.channel))

    @commands.command(name="verbose", aliases=["vb"], help="During a Ball-by-Ball broadcast: finish the current over ball-by-ball, then sim the REST of the match in verbose (one scoreboard card per over). Works in tournament matches too — stats and the result are recorded as normal.\nUsage: verbose")
    async def verbose(self, ctx):
        match = active_games.get(ctx.channel.id)
        if not match or not getattr(match, '_bbb_active', False):
            return await ctx.send("⚠️ No Ball-by-Ball broadcast is running in this channel — `cv verbose` only works while a 🎬 Ball-by-Ball sim is live.")
        if not _may_control_channel(ctx.author, ctx.channel.id):
            return await ctx.send(CONTROL_DENIED)
        if getattr(match, '_switch_to_verbose', False):
            return await ctx.send("⏳ Already queued — the verbose sim takes over as soon as this over ends.")
        match._switch_to_verbose = True
        await ctx.send("📋 **Got it!** Finishing this over ball-by-ball, then simming the rest of the match in verbose.")

    @commands.command(name="over", aliases=["oc", "overcard"], help="During a Verbose or Ball-by-Ball sim: finish the over being bowled, show its over card, then STOP before the next over and re-open the Over Hub with every option (interactive over, sim 1 over, verbose, ball-by-ball, impact sub).\nUsage: over")
    async def over_step(self, ctx):
        match = active_games.get(ctx.channel.id)
        if not match or not getattr(match, '_auto_loop', False):
            return await ctx.send("⚠️ No simulation is running in this channel — `cv over` only works while a 📋 Verbose or 🎬 Ball-by-Ball sim is live.")
        if not _may_control_channel(ctx.author, ctx.channel.id):
            return await ctx.send(CONTROL_DENIED)
        if getattr(match, '_step_over', False):
            return await ctx.send("⏳ Already queued — the Over Hub opens as soon as this over ends.")
        match._step_over = True
        await ctx.send("⏸️ **Got it!** Finishing this over, then pausing on the over card — you'll get the full Over Hub before the next over.")

    @commands.command(name="endmatch", aliases=["em"], help="Force cancel the current match or setup in this channel.\nUsage: endmatch")
    async def endmatch(self, ctx):
        if not _channel_has_activity(ctx.channel.id):
            return await ctx.send("⚠️ There is no active match or setup running in this channel.")
        if not _may_control_channel(ctx.author, ctx.channel.id):
            return await ctx.send(CONTROL_DENIED)
        cleared = _force_end_channel(ctx.channel.id)
        if cleared:
            await ctx.send("🛑 **Match and setup forcefully terminated.** Memory cleared.")
        else:
            await ctx.send("⚠️ There is no active match or setup running in this channel.")

    @commands.command(name="livematches", aliases=["live", "lms"], help="List every match/setup in progress with a link to its channel. Admins see all servers; everyone else sees this server only.\nUsage: livematches")
    async def livematches(self, ctx):
        is_admin = (ctx.author.id in OWNER_IDS or str(ctx.author.id) in get_auth_admins())
        my_guild = ctx.guild.id if ctx.guild else None

        def _in_scope(cid):
            if is_admin:
                return True
            ch = bot.get_channel(cid)
            return ch is not None and getattr(getattr(ch, "guild", None), "id", None) == my_guild

        lines = []
        for cid, m in list(active_games.items()):
            if _in_scope(cid):
                lines.append(f"🏏 {_describe_match(m)} — {_channel_link(cid)}")
        for cid in list(active_test_matches):
            if _in_scope(cid):
                lines.append(f"🧪 Test · {_describe_test(active_test_matches[cid])} — {_channel_link(cid)}")
        for cid, val in list(active_setups.items()):
            if _in_scope(cid):
                stage = val[0] if isinstance(val, tuple) else "setup"
                lines.append(f"⏳ Setup ({stage}) — {_channel_link(cid)}")
        for cid in list(active_drafts):
            if _in_scope(cid):
                lines.append(f"📝 Draft — {_channel_link(cid)}")

        if not lines:
            scope = "" if is_admin else " in this server"
            return await ctx.send(f"💤 No matches or setups are currently in progress{scope}.")

        e = discord.Embed(
            title=f"🔴 Live now — {len(lines)} active",
            description="\n".join(lines[:40]),
            color=0x1D4ED8
        )
        e.set_footer(text=("across all servers" if is_admin else f"in {ctx.guild.name}")
                     + (f"  ·  +{len(lines) - 40} more not shown" if len(lines) > 40 else ""))
        await ctx.send(embed=e)

    @commands.command(name="testplayer", aliases=["tp", "playertest", "test_player"],
                      help="Test up to 22 players in a live match. 1-11: they join a balanced XI vs a Weak/Balanced/Tough net side. 12-22: split into two even Test XIs that play each other. Engine picks the batting order — add a number after a name (\"Virat Kohli 3\") to pin their spot.\nUsage: testplayer")
    async def testplayer(self, ctx):
        if is_channel_restricted(str(ctx.channel.id)):
            return await ctx.send("❌ Matches are **disabled** in this channel.")
        if ctx.channel.id in active_games or ctx.channel.id in active_setups:
            return await ctx.send("❌ A match or setup is already in progress. Use `cv endmatch` to cancel it.")

        state = MatchSetupState(ctx.author, None, ctx.author.id, None)
        state.impact_player = False
        state.is_player_test = True
        active_setups[ctx.channel.id] = ("testplayer_setup", state)
        setup_states[ctx.channel.id] = state

        def _alive():   # endmatch clears the dicts - abort quietly if that happened
            return active_setups.get(ctx.channel.id, (None, None))[1] is state

        handed_off = False

        def _cleanup():
            if _alive():
                del active_setups[ctx.channel.id]
                # On hand-off, setup_states must SURVIVE until start_match pops it
                # endmatch flags state.cancelled through it, and cv order edits it.
                if not handed_off:
                    setup_states.pop(ctx.channel.id, None)

        def chk(m):
            return (m.author.id == ctx.author.id and m.channel.id == ctx.channel.id
                    and m.content.strip() and not m.content.lower().startswith("cv"))

        async def _ask(prompt):
            await ctx.send(prompt)
            try:
                msg = await self.bot.wait_for("message", timeout=90.0, check=chk)
            except asyncio.TimeoutError:
                return None
            return msg.content.strip() if _alive() else None

        try:
            # 1: collect ALL the names in one message (real DB ratings, overrides applied)
            raw = await _ask("🧪 **Player Test** — paste **all the players you want to test** in one message\n"
                             "*(one per line or comma-separated · **1-11** = they join one XI vs a net side · "
                             "**12-22** = split into two Test XIs that play each other)*\n"
                             "-# ✏️ A number **pins the batting spot** — `Virat Kohli 3` or `3. Virat Kohli` bats at #3. "
                             "No number = the engine picks the order.")
            if raw is None:
                return await ctx.send("⏳ **Cancelled** — no reply.")

            pool = apply_server_overrides(get_all_players(), str(ctx.guild.id) if ctx.guild else None)
            by_name = {p["name"].lower(): p for p in pool}
            tested = None
            for attempt in range(3):
                names = [s.strip() for line in raw.splitlines() for s in line.split(",") if s.strip()]
                if not 1 <= len(names) <= 22:
                    raw = await _ask(f"❌ That's **{len(names)}** names — I need **1-22**. Paste the list again:")
                    if raw is None:
                        return await ctx.send("⏳ **Cancelled** — no reply.")
                    continue
                found, missing, seen, pins = [], [], set(), {}
                for nm in names:
                    # a 1-11 pins the batting position - both "Virat Kohli 3" and
                    # "3. Virat Kohli" work (so a pasted numbered list IS the order)
                    pin = None
                    pm = re.match(r"^(\d{1,2})\s*[.):\-]?\s+(.*\S)$", nm)
                    if pm and 1 <= int(pm.group(1)) <= 11:
                        nm, pin = pm.group(2), int(pm.group(1))
                    else:
                        pm = re.match(r"^(.*\S)\s+(\d{1,2})$", nm)
                        if pm and 1 <= int(pm.group(2)) <= 11:
                            nm, pin = pm.group(1), int(pm.group(2))
                    cand = by_name.get(nm.lower())
                    if not cand:
                        close = difflib.get_close_matches(nm.lower(), list(by_name.keys()), n=1, cutoff=0.6)
                        cand = by_name.get(close[0]) if close else None
                    if not cand:
                        missing.append(nm)
                    elif cand["name"] not in seen:
                        seen.add(cand["name"])
                        found.append(dict(cand))
                        if pin:
                            pins[cand["name"]] = pin
                if missing:
                    err = ""
                    if found:
                        err += f"✅ **Found:** {', '.join(p['name'] for p in found)}\n"
                    err += (f"❌ **Not in the DB:** {', '.join(missing)}\n\n"
                            "Check the spellings and paste the **full list** again:")
                    raw = await _ask(err)
                    if raw is None:
                        return await ctx.send("⏳ **Cancelled** — no reply.")
                    continue
                tested = found
                break
            if tested is None:
                return await ctx.send("❌ **Test cancelled** — couldn't resolve the list.")
            await ctx.send(f"✅ **Testing {len(tested)}:** " +
                           ", ".join(f"{p['name']} ({_role_short(p)}" +
                                     (f" · pinned #{pins[p['name']]})" if p["name"] in pins else ")")
                                     for p in tested))

            # 3: difficulty of everyone else, relative to the tested players
            avg_ovr = sum(_player_overall(p) for p in tested) / len(tested)
            view = _TestDifficultyView(ctx.author.id)
            await ctx.send("⚔️ **What type of other players do you need?**\n"
                           "🟢 **Weak** — lower OVR than your test players\n"
                           "🟡 **Balanced** — nearly the same\n"
                           "🔴 **Tough** — higher OVR", view=view)
            await view.wait()
            if view.value is None or not _alive():
                return await ctx.send("⏳ **Cancelled** — no difficulty chosen.")
            target = max(40.0, min(95.0, avg_ovr + _TEST_DIFFICULTY[view.value]))

            # 4: format, then hand off to the NORMAL pitch/weather -> toss -> match flow
            fview = _TestFormatView(ctx.author.id)
            await ctx.send("🏏 **Format?**", view=fview)
            await fview.wait()
            if fview.value is None or not _alive():
                return await ctx.send("⏳ **Cancelled** — no format chosen.")
            state.format_overs = fview.value

            # Batting order: the ENGINE decides (_batting_order: rating + archetype +
            # role) - except players PINNED with a trailing number, who bat exactly there.
            if len(tested) <= 11:
                state.t1_name = "Test XI"
                state.t1_roster = _apply_order_pins(_batting_order(build_test_home_xi(tested, target)), pins)
                state.t2_name = "Net Opposition"
                state.t2_roster = _batting_order(build_test_away_xi(target))
            else:
                # 12-22 tested -> snake-split by OVR into two even sides that play EACH
                # OTHER; fillers (at the chosen difficulty) complete each XI.
                ranked = sorted(tested, key=_player_overall, reverse=True)
                side_a, side_b = [], []
                for i, p in enumerate(ranked):
                    (side_a if i % 4 in (0, 3) else side_b).append(p)
                state.t1_name = "Test XI A"
                state.t1_roster = _apply_order_pins(_batting_order(build_test_home_xi(side_a, target, prefix="A Net")), pins)
                state.t2_name = "Test XI B"
                state.t2_roster = _apply_order_pins(_batting_order(build_test_home_xi(side_b, target, prefix="B Net")), pins)
            state.home_team_id = ctx.author.id

            handed_off = True
            _cleanup()   # views/toss take over from here, exactly like a normal match
            if len(tested) <= 11:
                vs_line = f"**{state.t1_name}** (your picks + balanced fillers)  vs  **{state.t2_name}**"
            else:
                a_names = ", ".join(p["name"] for p in state.t1_roster if any(t["name"] == p["name"] for t in tested))
                b_names = ", ".join(p["name"] for p in state.t2_roster if any(t["name"] == p["name"] for t in tested))
                vs_line = f"**{state.t1_name}:** {a_names}\n**{state.t2_name}:** {b_names}"
            await ctx.send(f"🧪 **Test ready!**  ·  Fillers/opposition: **{view.value.title()}**\n{vs_line}\n"
                           f"-# ✏️ Tip: `Virat Kohli 3` (or `3. Virat Kohli`) in the list pins him to bat #3 — no number = engine decides.")
            await proceed_to_conditions(ctx.channel, state)
            return
        finally:
            _cleanup()

    # Match recovery
    @commands.command(name="resume", aliases=["forcehub", "showhub", "rescue"],
                      help="Recover a stuck match — re-shows whatever prompt was lost (over hub / bowler pick / next batter / toss / innings end).\nUsage: resume")
    async def resume_match_cmd(self, ctx):
        """If a Discord hiccup (5xx, timeout) eats the message carrying the next
        view, the match is alive in memory but has no buttons. This inspects the
        match state and re-issues the correct prompt. Re-showing a prompt never
        mutates match state, so it's safe even if the old view is still alive."""
        channel = ctx.channel
        match = active_games.get(channel.id)

        # 90-over Test matches live in their own registry with their own hub.
        if match is None and channel.id in active_test_matches:
            tmatch = active_test_matches[channel.id]
            try:
                await channel.send("🛟 **Match recovered — here's your Test hub again:**",
                                   embed=render_test_embed(tmatch), view=TestSimView(tmatch, channel.id))
            except Exception as e:
                await channel.send(f"❌ Couldn't rebuild the Test hub: {e}")
            return

        if match is None:
            if channel.id in active_setups:
                return await ctx.send("ℹ️ A match **setup** is in progress here (no live match yet). Re-run the last setup step, or `/endmatch` to scrap it and start over.")
            return await ctx.send("❌ No active match in this channel.")

        allowed = (ctx.author.id in (match.p1_id, match.p2_id)
                   or ctx.author.id == getattr(match, "manager_id", None)
                   or ctx.author.id in OWNER_IDS
                   or (ctx.guild and ctx.author.guild_permissions.administrator))
        if not allowed:
            return await ctx.send("❌ Only the players, the match manager, or a server admin can resume this match.")

        # Toss never finished -> re-issue the right toss prompt.
        if match.current_innings is None or match.innings1 is None:
            if match.toss_winner is not None:
                return await channel.send(f"🛟 Re-sending the toss decision — <@{match.toss_winner}>, choose:",
                                          view=TossDecisionView(match))
            if not match.is_ai_game:
                return await channel.send(f"🛟 Re-sending the toss — <@{match.p2_id}>, call the coin!",
                                          view=TossCallView(match))
            return await ctx.send("❌ This match never got past the toss — use `/endmatch` and start again.")

        # A DRS window lost to the crash can't be rebuilt mid-flight - decision stands.
        if getattr(match, "pending_drs", False):
            match.pending_drs = False
            await channel.send("⚖️ The pending **DRS window was lost** in the crash — the on-field decision stands.")

        await channel.send("🛟 **Resuming the match from its last saved state…**")
        innings = match.current_innings

        # Innings/match already decided -> the end-of-innings router handles 1st->2nd
        # innings, super overs, and full completion (incl. tournament recording).
        target = getattr(match, "target", match.innings1.total_runs + 1) if match.current_innings_num == 2 else None
        if (innings.wickets >= _match_max_wickets(match)
                or innings.total_balls >= match.max_balls
                or (target is not None and innings.total_runs >= target)):
            return await handle_innings_end(channel, match)

        # A wicket was waiting on the next-batter pick.
        if getattr(match, "pending_next_batter", False) and not _innings_is_over(match):
            return await prompt_next_batter(channel, match)

        # Headless / full-sim flows: re-enter the sim loop where it stopped.
        if getattr(match, "sim_only", False) or match.simulation_mode == "whole_match":
            return await loop_entire_match_simulation(channel, match)

        # Interactive flows:
        if getattr(match, "_pending_bowler", None):
            return await prompt_over_pacing_hub(channel, match)          # bowler picked, hub message lost
        if innings.total_balls % 6 == 0 and (innings.over_log or not innings.current_bowler):
            match.over_completed = False                                  # over just ended (or fresh over, no bowler)
            return await prompt_bowler_then_hub(channel, match)
        return await run_interactive_delivery_sequence(channel, match)    # mid-over -> bowl the next ball
