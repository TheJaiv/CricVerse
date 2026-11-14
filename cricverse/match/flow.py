"""Match progression, the match loops and super overs."""
import discord
import random
import asyncio
from core.subscription_manager import get_match_log_channel
from core import global_stats as gstats
from core import conditions_stats as cstats
from cricverse.access import CAREER_GUI_ENABLED, _CAREER_OK, career_live
from cricverse.state import _increment_match_count, active_games, bot
from cricverse.guards import _touch_channel
from cricverse.models.match import (
    BatterStats, CricketMatch, InningsState, _is_career_match, _match_max_wickets,
)
from cricverse.sim import _live_team, build_second_innings, execute_ball_math, get_smart_ai_bowler
from cricverse.render.embeds import render_embed_scoreboard, render_full_scorecard_embed
from cricverse.render.scorecard import extract_scorecard_players, generate_final_score_image
from cricverse.render.ccodi import generate_tournament_score_image
from core.render_pool import run_render



# ---- Match progression & loops ----

# `cv over` sits between verbose and ball-by-ball: the running sim finishes the over it is
# already on, shows that over's card, then stops before the next one and hands control back
# to the normal Over Hub - so the manager gets every usual option again (play the over
# interactively, sim one over, go verbose, go ball-by-ball, impact sub) instead of watching
# a whole innings run away. The loops only test the flag at a TRUE over boundary, so an
# over is never cut in half.

def _innings_finished(match: CricketMatch, innings: InningsState):
    """The innings-end test the sim loops run at the top of every iteration."""
    if innings.wickets >= _match_max_wickets(match) or innings.total_balls >= match.max_balls:
        return True
    return (match.current_innings_num == 2 and
            innings.total_runs >= getattr(match, "target", match.innings1.total_runs + 1))

def _step_over_stop_here(match: CricketMatch, innings: InningsState):
    """Should the running sim break off at this over boundary? False when the over that just
    finished also finished the INNINGS - the innings break owns the match from there, so the
    request is consumed and the auto-sim is switched off instead, which lands the manager at
    the hub for the next innings (rather than a pointless bowler pick for an over that will
    never be bowled)."""
    if not getattr(match, '_step_over', False):
        return False
    if not _innings_finished(match, innings):
        return True
    match._step_over = False
    match.simulation_mode = "interactive"
    match.verbose = False
    match.sim_only = False
    return False

async def _step_over_handoff(interaction, match: CricketMatch, innings: InningsState, card_sent: bool):
    """End the running auto-sim cleanly at an over boundary and re-open the Over Hub."""
    channel = interaction.channel if hasattr(interaction, 'channel') else interaction
    match._step_over = False
    match._switch_to_verbose = False   # a queued `cv verbose` is superseded by stepping
    match._bbb_active = False
    if not card_sent:
        # Card goes out BEFORE the per-over reset below, or the timeline is already wiped.
        await channel.send(embed=render_embed_scoreboard(match))
    innings.over_log.clear()
    innings.bouncers_in_over = 0; innings.cutters_in_over = 0
    innings.mystery_bowled_this_over = False
    # Drop out of auto-sim, exactly as the innings break does. Without this the next hub
    # pick inherits verbose/whole-match and runs away with the innings again.
    match.simulation_mode = "interactive"
    match.verbose = False
    match.sim_only = False
    await channel.send(f"⏸️ **Over {innings.total_balls // 6} complete** — paused before the next over.")
    await prompt_bowler_then_hub(channel, match)

async def advance_match_loop(interaction, match: CricketMatch):
    innings = match.current_innings
    
    max_w = _match_max_wickets(match)
    if innings.wickets >= max_w or innings.total_balls >= match.max_balls or (match.current_innings_num == 2 and innings.total_runs >= getattr(match, "target", match.innings1.total_runs + 1)):
        await handle_innings_end(interaction, match)
    else:
        if match.simulation_mode == "whole_match":
            await loop_entire_match_simulation(interaction, match)
        elif match.simulation_mode == "interactive":
            await run_interactive_delivery_sequence(interaction, match)

async def _auto_loop_guard(match: CricketMatch, coro):
    """Mark a match as 'an auto sim is running right now' for as long as `coro` runs, so
    `cv over` / `cv verbose` can tell whether there is anything to interrupt. Wrapping is
    used rather than setting the flag inside the loops because each loop has half a dozen
    exit paths (endmatch, runaway guard, bowler error, innings end, mode switch)."""
    match._auto_loop = True
    try:
        return await coro
    finally:
        match._auto_loop = False
        # A step request belongs to the sim it was typed at. If that sim ended on its own
        # first (innings over mid-over, endmatch, an error), drop it - otherwise it would
        # lie in wait and halt the NEXT sim after one over for no visible reason.
        match._step_over = False

async def loop_current_innings_simulation(interaction, match: CricketMatch):
    """Simulate the current innings only, then hand back to the Over Hub for the next innings."""
    return await _auto_loop_guard(match, _loop_current_innings_simulation(interaction, match))

async def _loop_current_innings_simulation(interaction, match: CricketMatch):
    channel = interaction.channel if hasattr(interaction, 'channel') else interaction

    _safety_deliveries = 0
    while True:
        # /endmatch (or anything that tears the match down) must stop the sim INSTANTLY
        # the loop only holds a private reference, so re-check the registry every ball.
        if active_games.get(channel.id) is not match:
            return
        _touch_channel(channel.id)   # a running sim is activity - don't let the reaper kill it
        # Runaway guard: abort a stuck innings (only ever bowling wides) instead of looping
        # forever - see loop_entire_match_simulation for the full rationale.
        _safety_deliveries += 1
        if _safety_deliveries > match.max_balls + 200:
            await channel.send("🚨 **Simulation aborted** — the innings got stuck. Match cancelled.")
            _force_end_channel(channel.id)
            return
        innings = match.current_innings
        max_w = _match_max_wickets(match)
        if innings.wickets >= max_w or innings.total_balls >= match.max_balls or (
                match.current_innings_num == 2 and
                innings.total_runs >= getattr(match, "target", match.innings1.total_runs + 1)):
            # Verbose: render the final partial over's card if the innings ended mid-over.
            if getattr(match, 'verbose', False) and innings.over_log:
                await channel.send(embed=render_embed_scoreboard(match))
                await asyncio.sleep(0.5)
            orig_sim_only = getattr(match, 'sim_only', False)
            match.sim_only = False   # always return to hub after this innings
            await handle_innings_end(interaction, match)
            match.sim_only = orig_sim_only
            break

        if innings.total_balls % 6 == 0 and not innings.over_log:
            await run_over_break_impact(channel, match, innings)
            if active_games.get(channel.id) is not match:
                return   # the impact offer paused us - /endmatch may have landed meanwhile
            # The bowler the user just picked at the hub bowls THIS over; the AI only
            # takes over from the following over onward.
            pending = getattr(match, '_pending_bowler', None)
            if pending:
                innings.current_bowler = pending
                match._pending_bowler = None
            else:
                new_bowler = get_smart_ai_bowler(innings, match.pitch, match.weather, match.format_overs)
                if not new_bowler:
                    await channel.send("🚨 **CRITICAL ERROR:** Could not find a valid bowler.")
                    if channel.id in active_games:
                        del active_games[channel.id]
                        _end_career_broadcast(channel.id)
                    return
                innings.current_bowler = new_bowler

        tb_before = innings.total_balls
        execute_ball_math(match)

        # Only run over-end housekeeping when a LEGAL ball actually completed the over.
        # A wide/no-ball leaves total_balls on the over boundary (6N); without this guard
        # the clear would wipe over_log mid-over and the next bowler-pick would re-select
        # a NEW bowler - the "verbose sim hands the over to a different bowler" bug.
        if innings.total_balls > tb_before and innings.total_balls % 6 == 0:
            _carded = getattr(match, 'verbose', False)
            if _carded:
                await channel.send(embed=render_embed_scoreboard(match))
                await asyncio.sleep(0.5)
            if _step_over_stop_here(match, innings):
                return await _step_over_handoff(interaction, match, innings, _carded)
            innings.over_log.clear()
            innings.bouncers_in_over = 0; innings.cutters_in_over = 0
            innings.mystery_bowled_this_over = False


async def loop_current_innings_bbb(interaction, match: CricketMatch):
    """Ball-by-ball verbose: post ONE live scoreboard per over and EDIT it after each
    delivery (at a readable pace), with a fresh card for every new over. Then hand back
    to the Over Hub for the next innings - same end-of-innings handling as the other sims."""
    return await _auto_loop_guard(match, _loop_current_innings_bbb(interaction, match))

async def _loop_current_innings_bbb(interaction, match: CricketMatch):
    channel = interaction.channel if hasattr(interaction, 'channel') else interaction
    BALL_DELAY = 1.3   # seconds between deliveries - fast enough to follow, slow enough to read

    def _innings_over(inn):
        return _innings_finished(match, inn)

    match._bbb_active = True   # lets `cv verbose` know a bbb broadcast owns this match
    _safety_deliveries = 0     # runaway guard - abort a stuck innings instead of editing forever
    while True:
        # /endmatch must stop a ball-by-ball broadcast INSTANTLY.
        if active_games.get(channel.id) is not match:
            match._bbb_active = False
            return
        _touch_channel(channel.id)   # a live broadcast is activity - don't let the reaper kill it
        innings = match.current_innings

        if _innings_over(innings):
            match._bbb_active = False
            match._switch_to_verbose = False
            orig_sim_only = getattr(match, 'sim_only', False)
            match.sim_only = False   # return to the hub for the next innings
            await handle_innings_end(interaction, match)
            match.sim_only = orig_sim_only
            break

        # Pick the over's bowler at a true over start (over_log empty so wides don't re-pick).
        if innings.total_balls % 6 == 0 and not innings.over_log:
            await run_over_break_impact(channel, match, innings)
            if active_games.get(channel.id) is not match:
                match._bbb_active = False
                return   # the impact offer paused us - /endmatch may have landed meanwhile
            # The hub-selected bowler gets THIS over; AI picks from the next over on.
            pending = getattr(match, '_pending_bowler', None)
            if pending:
                innings.current_bowler = pending
                match._pending_bowler = None
            else:
                new_bowler = get_smart_ai_bowler(innings, match.pitch, match.weather, match.format_overs)
                if not new_bowler:
                    await channel.send("🚨 **CRITICAL ERROR:** Could not find a valid bowler. Match stopped.")
                    if channel.id in active_games:
                        del active_games[channel.id]
                    match._bbb_active = False
                    return
                innings.current_bowler = new_bowler

        # Fresh scoreboard card for this over.
        try:
            over_msg = await channel.send(embed=render_embed_scoreboard(match))
        except Exception:
            over_msg = None

        # Bowl the over, one legal delivery at a time, editing the card after each.
        while True:
            if active_games.get(channel.id) is not match:
                match._bbb_active = False
                return   # /endmatch mid-over - stop dead, no more balls or edits
            if _innings_over(innings):
                break   # outer loop renders the final state + ends the innings cleanly
            tb_before = innings.total_balls
            execute_ball_math(match)
            _safety_deliveries += 1
            if _safety_deliveries > match.max_balls + 200:
                await channel.send("🚨 **Simulation aborted** — the innings got stuck. Match cancelled.")
                match._bbb_active = False
                _force_end_channel(channel.id)
                return
            await asyncio.sleep(BALL_DELAY)
            if over_msg is not None:
                try:
                    await over_msg.edit(embed=render_embed_scoreboard(match))
                except Exception:
                    pass
            # Over complete only when a LEGAL ball lands on the 6-ball boundary.
            if innings.total_balls > tb_before and innings.total_balls % 6 == 0:
                break

        # Reset per-over state for the next over's fresh card.
        innings.over_log.clear()
        innings.bouncers_in_over = 0; innings.cutters_in_over = 0
        innings.mystery_bowled_this_over = False

        # `cv over` was typed during this over: stop here (the live card above IS this
        # over's card) and hand the next over back to the Over Hub.
        if _step_over_stop_here(match, innings):
            return await _step_over_handoff(interaction, match, innings, card_sent=True)

        # `cv verbose` was typed during this over: the over is now complete (or the
        # innings ended mid-over) - hand the REST of the match to the verbose sim.
        # sim_only=True keeps innings 2 auto-simming instead of returning to the hub;
        # match end still flows through handle_innings_end, so tournament stats,
        # standings and the result dispatch are recorded exactly as normal.
        if getattr(match, '_switch_to_verbose', False):
            match._switch_to_verbose = False
            match._bbb_active = False
            match.verbose = True
            match.sim_only = True
            await channel.send("📋 **Over complete — switching to verbose simulation.** The rest of the match will be simmed over-by-over.")
            await loop_entire_match_simulation(interaction, match)
            return


async def loop_entire_match_simulation(interaction, match: CricketMatch):
    return await _auto_loop_guard(match, _loop_entire_match_simulation(interaction, match))

async def _loop_entire_match_simulation(interaction, match: CricketMatch):
    channel = interaction.channel if hasattr(interaction, 'channel') else interaction

    _safety_innings = match.current_innings_num
    _safety_deliveries = 0
    while True:
        # /endmatch must stop a running whole-match sim INSTANTLY.
        if active_games.get(channel.id) is not match:
            return
        _touch_channel(channel.id)   # a running sim is activity - don't let the reaper kill it
        innings = match.current_innings
        # Runaway guard: an innings can't take many more deliveries than its legal-ball limit
        # even with extras. If it does, the sim is stuck (e.g. only ever bowling wides) - abort
        # instead of editing the scoreboard forever and hammering the API.
        if match.current_innings_num != _safety_innings:
            _safety_innings = match.current_innings_num
            _safety_deliveries = 0
        _safety_deliveries += 1
        if _safety_deliveries > match.max_balls + 200:
            await channel.send("🚨 **Simulation aborted** — the innings got stuck. Match cancelled.")
            _force_end_channel(channel.id)
            return
        max_w = _match_max_wickets(match)
        if innings.wickets >= max_w or innings.total_balls >= match.max_balls or (match.current_innings_num == 2 and innings.total_runs >= getattr(match, "target", match.innings1.total_runs + 1)):
            # Verbose: if the innings ended MID-over (winning run / last wicket on a non-6th
            # ball), that final partial over's card was never shown - render it before the
            # scorecard so the last over isn't skipped.
            if getattr(match, 'verbose', False) and innings.over_log:
                await channel.send(embed=render_embed_scoreboard(match))
                await asyncio.sleep(0.5)
            await handle_innings_end(interaction, match)
            break

        # Only select a new bowler at the TRUE start of a new over (over_log empty = no
        # deliveries yet this over, including wides). This prevents wides from triggering
        # a mid-over bowler swap when total_balls % 6 == 0.
        if innings.total_balls % 6 == 0 and not innings.over_log:
            await run_over_break_impact(channel, match, innings)
            if active_games.get(channel.id) is not match:
                return   # the impact offer paused us - /endmatch may have landed meanwhile
            # A hub-selected bowler gets THIS over; AI picks from the next over on.
            pending = getattr(match, '_pending_bowler', None)
            if pending:
                innings.current_bowler = pending
                match._pending_bowler = None
            else:
                new_bowler = get_smart_ai_bowler(innings, match.pitch, match.weather, match.format_overs)
                if not new_bowler:
                    await channel.send("🚨 **CRITICAL ERROR:** Could not find a valid bowler to continue simulation. Match has been stopped.")
                    if channel.id in active_games:
                        del active_games[channel.id]
                    return
                innings.current_bowler = new_bowler

        tb_before = innings.total_balls
        execute_ball_math(match)

        # After each completed over (6 LEGAL balls), reset over-specific state so the
        # next iteration's bowler-selection guard (not over_log) triggers correctly.
        # Gating on total_balls increasing stops a wide/no-ball on the over boundary
        # from wiping over_log mid-over (which re-picks a different bowler).
        if innings.total_balls > tb_before and innings.total_balls % 6 == 0:
            # Send verbose scoreboard BEFORE clearing over_log so the timeline is visible
            _carded = getattr(match, 'verbose', False)
            if _carded:
                await channel.send(embed=render_embed_scoreboard(match))
                await asyncio.sleep(0.5)
            if _step_over_stop_here(match, innings):
                return await _step_over_handoff(interaction, match, innings, _carded)
            innings.over_log.clear()
            innings.bouncers_in_over = 0; innings.cutters_in_over = 0
            innings.mystery_bowled_this_over = False
            
class ODISuperOverPrompt(discord.ui.View):
    def __init__(self, match):
        super().__init__(timeout=120)
        self.match = match
        
    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.match.p1_id:
            await interaction.response.send_message("Only the Host can decide.", ephemeral=True)
            return False
        return True

    @discord.ui.button(label="Play Super Over", style=discord.ButtonStyle.success)
    async def yes_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer()
        await interaction.message.edit(view=None)
        await trigger_super_over(interaction.channel, self.match)

    @discord.ui.button(label="End as Tie", style=discord.ButtonStyle.danger)
    async def no_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer()
        await interaction.message.edit(view=None)
        self.match.tie_accepted = True
        await handle_innings_end(interaction, self.match)

def _so_reorder_batting(innings, opener_names):
    """Put the two chosen openers at the crease for a Super Over innings by reordering a COPY
    of the batting team (never the shared main-match team). Resets indices + fresh batting_stats
    (safe: the innings hasn't started). Returns True on success, False to fall back to default order."""
    try:
        players = list(innings.batting_team["players"])
        chosen, seen = [], set()
        for nm in opener_names:
            p = next((x for x in players if x["name"] == nm), None)
            if p and p["name"] not in seen:
                chosen.append(p); seen.add(p["name"])
        if len(chosen) < 2:
            return False
        rest = [p for p in players if p["name"] not in seen]
        new_players = chosen[:2] + rest + chosen[2:]
        innings.batting_team = {**innings.batting_team, "players": new_players}
        innings.current_striker_idx = 0
        innings.current_non_striker_idx = 1
        innings.next_batter_idx = 2
        innings.batting_stats = {p["name"]: BatterStats(p) for p in new_players}
        return True
    except Exception as e:
        print(f"super over reorder failed: {e}")
        return False


def _so_auto_openers(innings):
    """Auto-pick the two highest-rated batters as Super Over openers (sim / AI sides)."""
    try:
        top2 = sorted(innings.batting_team["players"], key=lambda p: p.get("bat", 0), reverse=True)[:2]
        _so_reorder_batting(innings, [p["name"] for p in top2])
    except Exception as e:
        print(f"super over auto-openers failed: {e}")


class SuperOverOpenersView(discord.ui.View):
    """Lets the batting side pick its 2 Super Over openers. Mirrors XISelectView."""
    def __init__(self, match, batting_uid, channel):
        super().__init__(timeout=120)
        self.match = match
        self.uid = batting_uid
        self.channel = channel
        self.picked = []          # player names, in order
        self._done = False
        self.update_ui()

    def update_ui(self):
        self.clear_items()
        players = self.match.current_innings.batting_team["players"]
        if len(self.picked) < 2:
            opts = [discord.SelectOption(label=p["name"], description=f"{p['role'].split('_')[0]} · {p.get('archetype','')}".strip(" ·"), value=p["name"])
                    for p in players if p["name"] not in self.picked][:25]
            sel = discord.ui.Select(placeholder=f"Pick opener {len(self.picked)+1} of 2...", options=opts)
            sel.callback = self.select_cb
            self.add_item(sel)
        undo = discord.ui.Button(label="Undo", style=discord.ButtonStyle.secondary, disabled=not self.picked)
        undo.callback = self.undo_cb
        self.add_item(undo)
        conf = discord.ui.Button(label="Confirm Openers", style=discord.ButtonStyle.success, disabled=len(self.picked) < 2)
        conf.callback = self.confirm_cb
        self.add_item(conf)

    async def interaction_check(self, interaction: discord.Interaction):
        if interaction.channel.id not in active_games or active_games[interaction.channel.id] != self.match:
            await interaction.response.send_message("❌ This match has ended.", ephemeral=True)
            return False
        if interaction.user.id != self.uid and interaction.user.id != getattr(self.match, "manager_id", None):
            await interaction.response.send_message("❌ Only the batting side can pick the Super Over openers.", ephemeral=True)
            return False
        return True

    async def select_cb(self, interaction: discord.Interaction):
        val = interaction.data["values"][0]
        if val not in self.picked:
            self.picked.append(val)
        self.update_ui()
        await interaction.response.edit_message(view=self)

    async def undo_cb(self, interaction: discord.Interaction):
        if self.picked:
            self.picked.pop()
        self.update_ui()
        await interaction.response.edit_message(view=self)

    async def confirm_cb(self, interaction: discord.Interaction):
        if self._done:
            return
        self._done = True
        await interaction.response.edit_message(view=None)
        innings = self.match.current_innings
        if not _so_reorder_batting(innings, self.picked):
            _so_auto_openers(innings)   # safety fallback
        s = innings.batting_team["players"]
        await interaction.channel.send(f"🧤 **Super Over openers — {innings.batting_team['name']}:** {s[0]['name']} & {s[1]['name']}")
        await prompt_bowler_then_hub(interaction.channel, self.match)

    async def on_timeout(self):
        if self._done:
            return
        self._done = True
        try:
            _so_auto_openers(self.match.current_innings)   # default to top-2 and carry on
            s = self.match.current_innings.batting_team["players"]
            await self.channel.send(f"⏳ Openers not picked in time — defaulting to **{s[0]['name']} & {s[1]['name']}**.")
            await prompt_bowler_then_hub(self.channel, self.match)
        except Exception as e:
            print(f"super over openers timeout fallback failed: {e}")


async def begin_super_over_innings(channel, match):
    """Start a Super Over innings: AI/sim sides auto-pick openers; human sides pick interactively.
    Always proceeds to bowling even if anything goes wrong (never stalls the Super Over)."""
    innings = match.current_innings
    batting_uid = match.batting_first_id if getattr(match, "current_innings_num", 1) == 1 else match.bowling_first_id
    ai_bats = getattr(match, "is_ai_game", False) and batting_uid == getattr(match, "p2_id", None)
    auto = getattr(match, "sim_only", False) or getattr(match, "is_club", False) or batting_uid is None or ai_bats

    if auto:
        _so_auto_openers(innings)
        if getattr(match, "sim_only", False):
            await loop_entire_match_simulation(channel, match)
        else:
            s = innings.batting_team["players"]
            await channel.send(f"🤖 **Super Over openers — {innings.batting_team['name']}:** {s[0]['name']} & {s[1]['name']}")
            await prompt_bowler_then_hub(channel, match)
        return

    try:
        view = SuperOverOpenersView(match, batting_uid, channel)
        view.message = await channel.send(
            f"🧤 <@{batting_uid}> — pick your **2 Super Over openers** for **{innings.batting_team['name']}** (order = who's on strike):",
            view=view,
        )
    except Exception as e:
        print(f"super over openers view failed, using defaults: {e}")
        await prompt_bowler_then_hub(channel, match)


async def trigger_super_over(channel, match: CricketMatch):
    # type(match) keeps a ClubMatch Super Over a ClubMatch (per-player turn control).
    so_match = type(match)(match.p1, match.p2, match.p1_id, match.p2_id, match.team1, match.team2, format_overs=1, pitch=match.pitch, weather=match.weather)
    so_match.is_super_over = True
    if getattr(match, "is_club", False):
        so_match.is_club = True
        so_match._caps = getattr(match, "_caps", {})
        so_match._cap_a_id = getattr(match, "_cap_a_id", None)
        so_match._cap_b_id = getattr(match, "_cap_b_id", None)
        so_match._club_per_side = getattr(match, "_club_per_side", None)
    # Chain every super over back to the ORIGINAL match (not the previous super over),
    # so repeated super overs still finalize the main match and image the decisive result.
    so_match.original_match_object = getattr(match, "original_match_object", match)
    so_match.super_over_number = getattr(match, "super_over_number", 0) + 1
    so_match.sim_only = getattr(match, 'sim_only', False)
    so_match.verbose = getattr(match, 'verbose', True)
    so_match.batting_first_id = match.bowling_first_id
    so_match.bowling_first_id = match.batting_first_id
    so_match.innings1 = InningsState(_live_team(match, match.innings2.batting_team),
                                     _live_team(match, match.innings1.batting_team))
    so_match.current_innings = so_match.innings1
    so_match.tournament_server_id = getattr(match, "tournament_server_id", None)
    so_match.tournament_match_id = getattr(match, "tournament_match_id", None)
    so_match.manager_id = getattr(match, "manager_id", None)
    so_match.tournament_name = getattr(match, "tournament_name", "TOURNAMENT")
    so_match.tournament_type = getattr(match, "tournament_type", None)
    active_games[channel.id] = so_match
    
    await channel.send("🚨 **SCORES ARE TIED!** 🚨\nGet ready for the **SUPER OVER!**\n*The team that batted second will bat first. Max 2 wickets.*")
    # Pick this innings' two openers (interactive) / auto-pick (sim/AI), then bowl.
    await begin_super_over_innings(channel, so_match)

async def _maybe_send_tbecs_ads(channel, match):
    """TBECS only: post the server's sponsor ads at an innings end. Silent for every
    other match type and when no ads are configured. Super-over innings are skipped
    so a tie-break doesn't spam the break ads again."""
    try:
        from league.tbecs_manager import is_tbecs_match, build_tbecs_ad_embeds
        if not is_tbecs_match(match) or getattr(match, "is_super_over", False):
            return
        sid = getattr(match, "tournament_server_id", None)
        if not sid:
            return
        embeds = build_tbecs_ad_embeds(sid)
        if embeds:
            await channel.send(embeds=embeds[:10])   # Discord caps a message at 10 embeds
    except Exception as _ad_err:
        print(f"TBECS ad send failed: {_ad_err}")


async def handle_innings_end(interaction_context, match: CricketMatch):
    # The wicket that ended the innings still set this; clearing it here stops a
    # stale "send in the next batter" prompt leaking into the next innings.
    match.pending_next_batter = False
    if getattr(match, "is_debut", False):   # Career debut: never start innings 2 - score the trial.
        await handle_debut_end(interaction_context, match)
        return
    if getattr(match, "is_scenario", False):   # Solo scenario: single innings, then settle.
        await handle_scenario_end(interaction_context, match)
        return
    channel = interaction_context if isinstance(interaction_context, discord.TextChannel) else interaction_context.channel

    if match.current_innings_num == 1:
        # The graphic waits in the render queue. A second call in that wait (`cv resume`,
        # a double press) must not post the break twice or roll the rain again.
        if getattr(match, "_ending_innings1", False):
            return
        match._ending_innings1 = True
        try:
            img_buf = None
            if _is_career_match(match):
                img_buf = await run_render(_career_summary_image, match)
            if img_buf is None:
                if getattr(match, "tournament_server_id", None):
                    img_buf = await run_render(generate_tournament_score_image, match)
                else:
                    img_buf = await run_render(generate_final_score_image, match)
            file = discord.File(fp=img_buf, filename="innings1_score.png")
            embed_full = render_full_scorecard_embed(match, 1)

            # Career matches also get the innings charts (runs per over + the top
            # scorer's wagon wheel), both read off the recorded ball history.
            if career_live is not None and CAREER_GUI_ENABLED and _is_career_match(match):
                try:
                    await career_live.post_innings_charts(channel, match.innings1)
                except Exception as _chart_err:
                    print(f"career innings charts failed: {_chart_err}")

            match.current_innings_num = 2
        finally:
            match._ending_innings1 = False
        match.innings2 = build_second_innings(match)
        match.current_innings = match.innings2
        
        # DLS INTERRUPT SYSTEM
        target = match.innings1.total_runs + 1
        dls_msg = ""
        rain_chances = {"Light Rain": 0.15, "Drizzle": 0.30, "Heavy Rain": 0.65, "Thunderstorm": 0.85}
        if match.weather in rain_chances and random.random() < rain_chances[match.weather]:
            if match.weather in ["Light Rain", "Drizzle"]:
                # Minor delay: Lose at most 15% of the match
                lost_overs = random.randint(1, max(1, int(match.format_overs * 0.15)))
            else:
                # Major delay: Lose between 15% and 45% of the match
                lost_overs = random.randint(max(2, int(match.format_overs * 0.15)), max(2, int(match.format_overs * 0.45)))
                
            revised_overs = match.format_overs - lost_overs
            match.original_format_overs = match.format_overs
            match.format_overs = revised_overs
            match.max_balls = revised_overs * 6
            
            # Basic DLS Target Approximation (Resources scale non-linearly)
            resource_remaining = revised_overs / (revised_overs + lost_overs)
            target = int(match.innings1.total_runs * (resource_remaining ** 0.85)) + 1
            match.target = target
            match.dls_active = True
            dls_msg = f"\n\n🌧️ **RAIN DELAY!** Play was interrupted.\nThe match has been reduced to **{revised_overs} overs**.\n🎯 **Revised DLS Target:** **{target} runs**."
        else:
            match.target = target
            
        # A failed innings-break post (e.g. a rate limit after a long verbose 1st innings) must
        # NOT stop the 2nd innings from starting - otherwise the match is stranded mid-way in
        # active_games (channel stuck, `cv livematches` keeps showing it).
        try:
            await channel.send(
                f"🏁 **Innings 1 Complete!** Target set: **{match.innings1.total_runs + 1} runs** to win.{dls_msg}\nHere is the detailed scorecard and broadcast graphic:",
                embed=embed_full,
                file=file
            )
        except Exception as _inn1_err:
            print(f"Innings 1 scorecard post failed (continuing to innings 2): {_inn1_err}")

        # TBECS innings-break ads (no-op for every other match type).
        await _maybe_send_tbecs_ads(channel, match)

        # Reset per-innings sim controls so the 2nd innings starts FRESH at the hub.
        # Otherwise a "Sim Innings (Verbose)" / whole-match pick from the 1st innings leaks
        # in - e.g. "Sim 1 Over" in the 2nd innings would auto-sim the whole innings verbose.
        if not getattr(match, 'sim_only', False):
            match.simulation_mode = "interactive"
            match.verbose = False

        # Pass channel directly - no more DummyInteraction needed
        if getattr(match, 'is_super_over', False):
            # Super Over innings 2: pick openers (interactive) / auto (sim·AI), then bowl.
            await begin_super_over_innings(channel, match)
        elif getattr(match, 'sim_only', False):
            await channel.send("*Simulating 2nd Innings... ⚙️*")
            await loop_entire_match_simulation(channel, match)
        elif getattr(match, "is_club", False):
            await prompt_club_openers(channel, match)
        else:
            await prompt_bowler_then_hub(channel, match)

    else:
        inn1 = match.innings1
        inn2 = match.innings2
        target = getattr(match, "target", inn1.total_runs + 1)
        is_tied = (inn2.total_runs == target - 1)
        
        if is_tied and not getattr(match, "tie_accepted", False) and not getattr(match, 'is_super_over', False):
            # DLS may have reduced format_overs - judge the tie rule by the ORIGINAL format.
            if getattr(match, "original_format_overs", match.format_overs) != 50:
                # Show the completed (tied) scoreboard before the Super Over begins.
                try:
                    _tie_img = await run_render(generate_tournament_score_image, match) if getattr(match, "tournament_server_id", None) else await run_render(generate_final_score_image, match)
                    await channel.send(
                        "🤝 **SCORES LEVEL — THE MATCH IS TIED!** Final scoreboard before the Super Over:",
                        file=discord.File(fp=_tie_img, filename="tied_scoreboard.png"),
                    )
                except Exception as _tie_err:
                    print(f"Tied scoreboard render failed: {_tie_err}")
                await trigger_super_over(channel, match)
                return

            else:
                await channel.send("🏆 **The Match has TIED!** Do you want to play a Super Over?", view=ODISuperOverPrompt(match))
                return
        if is_tied and getattr(match, 'is_super_over', False):
            _son = getattr(match, "super_over_number", 1)
            await channel.send(f"🤯 **SUPER OVER #{_son} IS TIED TOO!** On to **Super Over #{_son + 1}**!")
            await trigger_super_over(channel, match)
            return

        match_to_finalize = match
        is_so_finish = getattr(match, 'is_super_over', False) and hasattr(match, 'original_match_object')
        if is_so_finish:
            original_match = match.original_match_object
            so_winner_name = match.innings2.batting_team['name'] if match.innings2.total_runs > match.innings1.total_runs else match.innings1.batting_team['name']
            original_match.tiebreak_winner_name = so_winner_name
            match_to_finalize = original_match

        # Increment counter BEFORE generating image so the scorecard shows the correct match number.
        # Skip super overs - they're continuations, not standalone matches.
        if (not getattr(match_to_finalize, 'is_super_over', False)
                and not getattr(match_to_finalize, 'is_player_test', False)):
            _base = getattr(match_to_finalize, 'original_format_overs', match_to_finalize.format_overs)
            _increment_match_count("odi" if _base == 50 else "t20")
            # Off-thread: conditions_stats does a Mongo upsert per match and global
            # stats may push to Mongo - neither belongs on the event loop at the exact
            # moment a match ends and everyone is clicking buttons.
            try:
                await asyncio.to_thread(gstats.record_limited_overs_match, match_to_finalize)
            except Exception as _gs_err:
                print(f"Global stats record failed: {_gs_err}")
            try:
                await asyncio.to_thread(cstats.record_limited_overs_match, match_to_finalize)
            except Exception as _cs_err:
                print(f"Conditions stats record failed: {_cs_err}")

        # At a Super Over's end, show the SUPER OVER's own summary (the main-match scoreboard was
        # already shown when scores tied). A normal match shows itself. Result recording below
        # always uses match_to_finalize (the main match) so stats/standings/bracket stay correct.
        img_match = match if is_so_finish else match_to_finalize
        try:
            img_buf = None
            if _is_career_match(img_match):
                img_buf = await run_render(_career_summary_image, img_match, final=True)
            if img_buf is None:
                if getattr(img_match, "tournament_server_id", None):
                    img_buf = await run_render(generate_tournament_score_image, img_match)
                else:
                    img_buf = await run_render(generate_final_score_image, img_match)
            embed_full = render_full_scorecard_embed(img_match, 2)
        except Exception as _img_err:
            print(f"Summary image failed ({'super over' if is_so_finish else 'match'}): {_img_err}")
            try:
                img_buf = await run_render(generate_final_score_image, match_to_finalize)
                embed_full = render_full_scorecard_embed(match_to_finalize, 2)
            except Exception as _img_err2:
                # Even the fallback render failed - keep going so the match is still cleaned up.
                print(f"Fallback scorecard render also failed: {_img_err2}")
                img_buf = None
                embed_full = None

        if is_so_finish:
            _son = getattr(match, "super_over_number", 1)
            header = f"🤯 **SUPER OVER #{_son} — {match_to_finalize.tiebreak_winner_name} win it!** Super Over summary:"
        else:
            header = "🏆 **Match over! Here is the final detailed scorecard and broadcast graphic:**"
        # A failed final post (e.g. a rate limit after a long verbose broadcast) must NOT abort
        # finalisation - the match still has to be removed from active_games further down, or
        # `cv livematches` / the channel stay stuck showing a finished match as live.
        scorecard_msg = None
        try:
            if img_buf is not None:
                file = discord.File(fp=img_buf, filename="final_scoreboard.png")
                scorecard_msg = await channel.send(header, embed=embed_full, file=file)
            else:
                scorecard_msg = await channel.send(header, embed=embed_full)
        except Exception as _send_err:
            print(f"Final scorecard post failed (finalising anyway): {_send_err}")

        # Career: the second innings gets its charts here. They were only ever
        # posted at the innings-1 break, so a chase never produced one.
        if career_live is not None and CAREER_GUI_ENABLED and _is_career_match(match_to_finalize):
            try:
                _chart_inn = getattr(match_to_finalize, "innings2", None) or match_to_finalize.innings1
                await career_live.post_innings_charts(channel, _chart_inn)
            except Exception as _chart_err:
                print(f"career innings-2 charts failed: {_chart_err}")

        # TBECS second-innings (match end) ads - shown at every innings end per spec.
        try:
            await _maybe_send_tbecs_ads(channel, match_to_finalize)
        except Exception as _ads_err:
            print(f"TBECS end-of-match ads failed: {_ads_err}")

        # Send scorecard to match log channel if configured for this server.
        # TBECS log channels are branded-only: if the TBECS card failed to render
        # (generic fallback went to the match channel), skip the log post entirely.
        _log_ok = (getattr(match_to_finalize, "tournament_type", None) != "tbecs"
                   or getattr(img_match, "_tbecs_card_ok", False))
        if channel.guild and _log_ok:
            log_channel_id = get_match_log_channel(str(channel.guild.id))
            if log_channel_id:
                try:
                    log_channel = bot.get_channel(int(log_channel_id))
                    if log_channel:
                        img_buf.seek(0)
                        log_file = discord.File(fp=img_buf, filename="final_scoreboard.png")
                        t1 = match_to_finalize.innings1.batting_team["name"]
                        t2 = match_to_finalize.innings2.batting_team["name"]
                        _cardlink = f"\n🔗 Scorecard: {scorecard_msg.jump_url}" if scorecard_msg else ""
                        await log_channel.send(
                            f"📋 **Match Log** · {t1} vs {t2} · <#{channel.id}>{_cardlink}",
                            file=log_file
                        )
                except Exception as _log_err:
                    print(f"Match log send failed: {_log_err}")

        if getattr(match_to_finalize, "tournament_server_id", None):
            try:
                match_to_finalize._scorecard_players = extract_scorecard_players(match_to_finalize)
            except Exception as _e:
                print(f"Could not extract scorecard players: {_e}")
                match_to_finalize._scorecard_players = None

        if getattr(match_to_finalize, "is_club", False) and _CAREER_OK:
            try:
                await _club_match_payout(channel, match_to_finalize)
            except Exception as _e:
                print(f"Club match payout failed: {_e}")

        if getattr(match_to_finalize, "is_draft", False):
            try:
                await _record_draft_result(channel, match_to_finalize)
            except Exception as _e:
                print(f"Draft result record failed: {_e}")

        if channel.id in active_games:
            del active_games[channel.id]
        _end_career_broadcast(channel.id)

        if getattr(match_to_finalize, "tournament_server_id", None):
            bot.dispatch("tournament_match_complete", match_to_finalize, channel)


def _bind_later_names():
    """Called by cricverse/__init__.py once every module has loaded: these
    names are defined in modules later in the load order."""
    global _career_summary_image, _club_match_payout, _end_career_broadcast, _force_end_channel, _record_draft_result, handle_debut_end
    global handle_scenario_end, prompt_bowler_then_hub, prompt_club_openers, run_interactive_delivery_sequence, run_over_break_impact
    from cricverse.views.over_hub import (
        _career_summary_image, _end_career_broadcast, prompt_bowler_then_hub,
        run_interactive_delivery_sequence,
    )
    from cricverse.career_matches import (
        _club_match_payout, handle_debut_end, handle_scenario_end, prompt_club_openers,
    )
    from cricverse.test_match import _force_end_channel
    from cricverse.impact import run_over_break_impact
    from cricverse.owner import _record_draft_result
