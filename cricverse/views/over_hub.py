"""Over hub and the bowling, batting and DRS views."""
import discord
import random
import asyncio
import io
import os
from PIL import Image
from league.tournament_manager import get_server_tournament, theme_logo_file
from cricverse.access import (
    CAREER_GUI_ENABLED, CM, _CAREER_OK, career_drs, career_fielding, career_live,
)
from cricverse.state import active_games
from cricverse.models.match import (
    CricketMatch, _bowler_is_bot, _is_bot_uid, _is_career_match, _match_max_wickets,
    _striker_is_bot,
)
from cricverse.sim import execute_ball_math, get_smart_ai_bowler
from cricverse.render.embeds import (
    get_player_of_the_match, render_embed_scoreboard, render_wicket_summary,
)
from cricverse.match.flow import (
    advance_match_loop, handle_innings_end, loop_current_innings_bbb,
    loop_current_innings_simulation,
)
from core.render_pool import run_render


# ---- Over hub & interactive menus ----

def _insert_next_batter(innings, match, sel_idx):
    """Bring the chosen batter (currently at sel_idx) into the next batting slot and put
    them at the OUT batter's crease end.

    Why not just `current_striker_idx = next_batter_idx`: if the wicket fell on the LAST
    ball of an over, the engine has already done its end-of-over strike swap using the
    dismissed batter's index - so the out batter (prev_striker_idx) is now sitting at the
    NON-striker index and the surviving partner is the striker. Blindly overwriting the
    striker would orphan the survivor (he shows as a 3rd batter on the card and the
    non-striker pointer keeps pointing at a dismissed man, which also makes _solo_batting
    read True forever and kills all further strike rotation). So we replace whichever
    crease end currently points at the out batter."""
    players = innings.batting_team["players"]
    nb = innings.next_batter_idx
    players[nb], players[sel_idx] = players[sel_idx], players[nb]
    innings.next_batter_idx += 1
    out_idx = getattr(match, "prev_striker_idx", innings.current_striker_idx)
    if innings.current_non_striker_idx == out_idx:
        innings.current_non_striker_idx = nb     # over-end wicket: new man to the non-striker end
    else:
        innings.current_striker_idx = nb         # normal wicket: new man takes strike


async def prompt_next_batter(interaction, match: CricketMatch):
    channel = interaction.channel if hasattr(interaction, 'channel') else interaction
    uid = match.get_striker_user_id()
    innings = match.current_innings
    if getattr(match, "is_debut", False):   # Career debut: the trial ends the moment YOU are out.
        bs = innings.batting_stats.get(match.debut_player_name)
        if bs and bs.dismissal != "not out":
            await handle_debut_end(interaction, match)
            return
    if getattr(match, "is_scenario", False):   # Scenario: ends the moment YOU are out.
        bs = innings.batting_stats.get(match.scenario_player_name)
        if bs and bs.dismissal != "not out":
            await handle_scenario_end(interaction, match)
            return
    # Innings is over once the wicket cap is reached - Super Over = 2, normal = 10.
    # (Without this, a Super Over wouldn't stop at 2 because the rest of the XI is still
    #  "available", so it would try to send a 3rd batter and crash the flow.)
    if innings.wickets >= _match_max_wickets(match):
        await handle_innings_end(interaction, match)
        return
    is_club = getattr(match, "is_club", False)
    if is_club:
        uid = match.batting_captain_id() or uid

    # Players who can still come in: not yet batted AND not out.
    available = [p for p in innings.batting_team["players"][innings.next_batter_idx:]
                 if innings.batting_stats[p["name"]].dismissal == "not out"]

    if not available:
        if is_club:
            # Career last-man rule: if the non-striker survivor is still in, he bats ALONE.
            try:
                ns_idx = innings.current_non_striker_idx
                ns = innings.batting_team["players"][ns_idx]
                if innings.batting_stats[ns["name"]].dismissal == "not out":
                    out_idx = innings.current_striker_idx
                    innings.current_striker_idx = ns_idx        # survivor takes strike
                    innings.current_non_striker_idx = out_idx    # out placeholder => solo detected
                    await channel.send(f"🧍 **{ns['name']}** is the last man in — batting **alone** (keeps strike on odd runs)!")
            except Exception:
                pass
        await run_interactive_delivery_sequence(interaction, match)
        return

    if is_club and _is_bot_uid(uid):
        # Bot captain sends in the best available batsman.
        best = max(available, key=lambda p: p["bat"])
        idx = next(i for i, p in enumerate(innings.batting_team["players"]) if p["name"] == best["name"])
        _insert_next_batter(innings, match, idx)
        await channel.send(f"🤖 **{innings.batting_team['name']}** (bot) sends in **{best['name']}**.")
        await run_interactive_delivery_sequence(interaction, match)
        return

    options = []
    for p in available:
        role_short = p["role"].split("_")[0]
        options.append(discord.SelectOption(label=p["name"], description=f"{role_short} · {p.get('archetype','')}".strip(" ·"), value=p["name"]))

    view = discord.ui.View(timeout=300)
    select = discord.ui.Select(placeholder="Select the next batter…", options=options[:25])

    async def interaction_check(inter: discord.Interaction) -> bool:
        if inter.channel.id not in active_games or active_games[inter.channel.id] != match:
            await inter.response.send_message("❌ Match ended.", ephemeral=True)
            return False
        if inter.user.id != uid and inter.user.id != getattr(match, "manager_id", None):
            await inter.response.send_message("❌ Only the batting captain selects the next batter." if is_club else "Not your turn.", ephemeral=True)
            return False
        return True
    view.interaction_check = interaction_check

    async def cb(inter: discord.Interaction):
        if getattr(view, "_picked", False):     # guard against a double-tap selecting two batters
            return await inter.response.defer()
        view._picked = True
        sel_name = select.values[0]
        idx = next(i for i, p in enumerate(innings.batting_team["players"]) if p["name"] == sel_name)
        _insert_next_batter(innings, match, idx)
        await inter.response.defer()
        await inter.message.edit(view=None)
        await run_interactive_delivery_sequence(inter, match)

    select.callback = cb
    view.add_item(select)

    who = "batting captain" if is_club else "batting team"
    msg = f"🧢 <@{uid}> ({who}) — select the next batter to walk in:"
    if getattr(match, "impact_player", False):
        msg += "\n💡 *(Need to sub someone in? Run `/impactplayer` first!)*"
    await channel.send(msg, view=view)

async def prompt_new_over_bowler(interaction, match: CricketMatch):
    innings = match.current_innings
    bowler_uid = match.get_bowler_user_id()
    if getattr(match, "is_club", False):
        bowler_uid = match.bowling_captain_id() or bowler_uid
    channel = interaction.channel if hasattr(interaction, 'channel') else interaction
    
    if match.is_ai_game and bowler_uid == match.p2_id:
        new_bowler = get_smart_ai_bowler(innings, match.pitch, match.weather, match.format_overs)
        if not new_bowler:
            await channel.send("🚨 **CRITICAL ERROR:** Could not find a valid bowler to proceed. The match cannot continue. Please use `/endmatch`.")
            return
        innings.current_bowler = new_bowler
        innings.over_log.clear()
        innings.bouncers_in_over = 0; innings.cutters_in_over = 0
        innings.mystery_bowled_this_over = False
        
        class DummyInt: pass
        dummy = DummyInt()
        dummy.channel = channel
        await run_interactive_delivery_sequence(dummy, match)
        return

    actual_bowlers = []
    for p in innings.bowling_team["players"]:
        if not getattr(innings.bowling_stats.get(p["name"]), "is_subbed_out", False):
            if "Bowler" in p["role"] or "All-Rounder" in p["role"]:
                actual_bowlers.append(p)
            
    options = []
    bowler_quota = getattr(match, "bowler_quota", None) or max(1, (match.format_overs + 4) // 5)
    for p in actual_bowlers:
        stats = innings.bowling_stats[p["name"]]
        rem = bowler_quota - (stats.balls_bowled // 6)
        
        if rem <= 0:
            suffix = " (Quota Full)"
        elif innings.current_bowler and innings.current_bowler["name"] == p["name"]:
            suffix = f" ({rem} Over Rem) - Prev"
        else:
            suffix = f" ({rem} Over Rem)"
            
        options.append(discord.SelectOption(label=f"{p['name']}{suffix}", value=p["name"]))
        
    view = discord.ui.View()
    select = discord.ui.Select(placeholder="Select Bowler for Next Over...", options=options[:25])
    
    async def b_callback(inter: discord.Interaction):
        b_name = select.values[0]
        b_stats = innings.bowling_stats[b_name]
        
        if b_stats.balls_bowled // 6 >= bowler_quota or (innings.current_bowler and innings.current_bowler["name"] == b_name):
            await inter.response.send_message("❌ Illegal selection.", ephemeral=True)
            return
            
        innings.current_bowler = next(p for p in innings.bowling_team["players"] if p["name"] == b_name)
        innings.over_log.clear()
        innings.bouncers_in_over = 0; innings.cutters_in_over = 0
        innings.mystery_bowled_this_over = False
        await inter.response.defer()
        await inter.message.edit(view=None)
        await run_interactive_delivery_sequence(inter, match)
        
    select.callback = b_callback
    view.add_item(select)
    
    async def interaction_check(inter: discord.Interaction) -> bool:
        if inter.channel.id not in active_games or active_games[inter.channel.id] != match:
            await inter.response.send_message("❌ This match has been ended.", ephemeral=True)
            return False
        if inter.user.id != bowler_uid and inter.user.id != getattr(match, "manager_id", None):
            await inter.response.send_message("Not your turn.", ephemeral=True)
            return False
        return True
    view.interaction_check = interaction_check
    
    msg = f"🏏 <@{bowler_uid}>, select bowler for Over {innings.total_balls // 6 + 1}:"
    if getattr(match, "impact_player", False):
        msg += "\n💡 *(Need to sub someone in? Run `/impactplayer` first!)*"
    await channel.send(msg, view=view)

async def prompt_bowler_then_hub(interaction, match: CricketMatch):
    """Show bowler select dropdown first, then over hub. For AI-bowling games, AI picks and hub shows directly."""
    innings = match.current_innings
    channel = interaction.channel if hasattr(interaction, 'channel') else interaction
    bowler_uid = match.get_bowler_user_id()
    if getattr(match, "is_club", False):
        bowler_uid = match.bowling_captain_id() or bowler_uid

    # AI game where AI is bowling: AI picks, reset over state, show hub directly
    if match.is_ai_game and bowler_uid == match.p2_id:
        new_bowler = get_smart_ai_bowler(innings, match.pitch, match.weather, match.format_overs)
        if not new_bowler:
            await channel.send("🚨 **CRITICAL ERROR:** Could not find a valid bowler to proceed. The match cannot continue. Please use `/endmatch`.")
            return
        innings.current_bowler = new_bowler
        innings.over_log.clear()
        innings.bouncers_in_over = 0; innings.cutters_in_over = 0
        innings.mystery_bowled_this_over = False
        # Career debut / scenario / club: no Sim hub - go straight to interactive play.
        if getattr(match, "is_debut", False) or getattr(match, "is_club", False) or getattr(match, "is_scenario", False):
            await run_interactive_delivery_sequence(interaction, match)
        else:
            await prompt_over_pacing_hub(interaction, match)
        return

    # Bowling scenario: YOU bowl every over - auto-select the player, no dropdown/quota.
    if getattr(match, "is_scenario", False) and getattr(match, "scenario_mode", "bat") == "bowl":
        innings.current_bowler = innings.bowling_team["players"][0]
        innings.over_log.clear()
        innings.bouncers_in_over = 0; innings.cutters_in_over = 0
        innings.mystery_bowled_this_over = False
        await run_interactive_delivery_sequence(interaction, match)
        return

    # Club match with a BOT captain bowling: bot auto-picks the next bowler.
    if getattr(match, "is_club", False) and _is_bot_uid(bowler_uid):
        new_bowler = get_smart_ai_bowler(innings, match.pitch, match.weather, match.format_overs)
        if not new_bowler:
            new_bowler = next((p for p in innings.bowling_team["players"]
                               if not innings.current_bowler or p["name"] != innings.current_bowler["name"]), None)
        if not new_bowler:
            await channel.send("🚨 No valid bowler for the bot — ending. Use `cv endmatch`.")
            return
        innings.current_bowler = new_bowler
        innings.over_log.clear()
        innings.bouncers_in_over = 0; innings.cutters_in_over = 0
        innings.mystery_bowled_this_over = False
        await channel.send(f"🤖 **{innings.bowling_team['name']}** (bot) brings on **{new_bowler['name']}**.")
        await run_interactive_delivery_sequence(interaction, match)
        return

    # Human bowling: show bowler select, then show hub after selection
    actual_bowlers = [p for p in innings.bowling_team["players"]
                      if not getattr(innings.bowling_stats.get(p["name"]), "is_subbed_out", False)
                      and ("Bowler" in p["role"] or "All-Rounder" in p["role"])]

    bowler_quota = getattr(match, "bowler_quota", None) or max(1, (match.format_overs + 4) // 5)
    options = []
    for p in actual_bowlers:
        stats = innings.bowling_stats[p["name"]]
        rem = bowler_quota - (stats.balls_bowled // 6)
        if rem <= 0:
            suffix = " (Quota Full)"
        elif innings.current_bowler and innings.current_bowler["name"] == p["name"]:
            suffix = f" ({rem} Over Rem) - Prev"
        else:
            suffix = f" ({rem} Over Rem)"
        options.append(discord.SelectOption(label=f"{p['name']}{suffix}", value=p["name"]))

    if not options:
        await channel.send("🚨 **ERROR:** No eligible bowlers available.")
        return

    # No timeout: a bowler pick can sit past 5 min in a live match (someone steps away);
    # a discarded view would freeze the over, and the match can't progress without a bowler.
    view = discord.ui.View(timeout=None)
    select = discord.ui.Select(
        placeholder=f"🎳 Pick bowler for Over {innings.total_balls // 6 + 1}...",
        options=options[:25]
    )

    async def b_callback(inter: discord.Interaction):
        b_name = select.values[0]
        b_stats = innings.bowling_stats[b_name]
        if b_stats.balls_bowled // 6 >= bowler_quota or (innings.current_bowler and innings.current_bowler["name"] == b_name):
            try:
                await inter.response.send_message("❌ Illegal selection (quota full or same bowler back-to-back).", ephemeral=True)
            except discord.NotFound:
                pass
            return
        match._pending_bowler = next(p for p in innings.bowling_team["players"] if p["name"] == b_name)
        # The interaction token can be dead (10062) if the loop stalled between render and
        # click. defer()/edit then 404 - but the downstream flow only needs the channel
        # (bot token), so swallow the failure and keep the over progressing instead of
        # crashing the match. The dropdown is removed via the bot-token message edit below.
        try:
            await inter.response.defer()
        except discord.NotFound:
            pass
        try:
            await inter.message.edit(view=None)
        except discord.HTTPException:
            pass
        if getattr(match, "is_club", False):
            # Club matches are interactive-only - no Sim hub. Apply the bowler and bowl.
            innings.current_bowler = match._pending_bowler
            match._pending_bowler = None
            innings.over_log.clear()
            innings.bouncers_in_over = 0; innings.cutters_in_over = 0
            innings.mystery_bowled_this_over = False
            await run_interactive_delivery_sequence(inter, match)
        else:
            await prompt_over_pacing_hub(inter, match)

    select.callback = b_callback
    view.add_item(select)

    async def interaction_check(inter: discord.Interaction) -> bool:
        if inter.channel.id not in active_games or active_games[inter.channel.id] != match:
            await inter.response.send_message("❌ This match has been ended.", ephemeral=True)
            return False
        if inter.user.id != bowler_uid and inter.user.id != getattr(match, "manager_id", None):
            await inter.response.send_message("❌ Not your turn.", ephemeral=True)
            return False
        return True
    view.interaction_check = interaction_check

    msg = f"🎳 <@{bowler_uid}>, pick your bowler for **Over {innings.total_balls // 6 + 1}**:"
    if getattr(match, "impact_player", False):
        msg += "\n💡 *(Need to sub someone in? Run `/impactplayer` first!)*"
    # Career: the over break is exactly where a player needs to see the state of
    # the match, so this prompt carries the card like every other career turn.
    if _is_career_match(match):
        await _career_turn(channel, match, msg, view)
    else:
        await channel.send(msg, view=view)

def _overcard_controller_id(match):
    """Discord id of who drives the Over Hub: the human on the BOWLING side - they decide
    how the over is played (interactive / sim / etc). Falls back to the host when the
    bowling side is AI/bot/unknown (e.g. AI-bowling games where get_bowler_user_id() is
    None), so the hub can never softlock waiting on a non-human."""
    uid = match.get_bowler_user_id()
    if uid is None or _is_bot_uid(uid):
        return match.p1_id
    return uid

def _overcard_batter_id(match):
    """The human on the BATTING side - who inherits the Over Hub when the bowling side goes
    idle for 5 min. Falls back to whichever human player isn't the bowling controller (and
    finally the host) so we always have someone real to hand control to."""
    uid = match.get_striker_user_id()
    if uid is not None and not _is_bot_uid(uid):
        return uid
    ctrl = _overcard_controller_id(match)
    for cand in (match.p1_id, match.p2_id):
        if cand and not _is_bot_uid(cand) and cand != ctrl:
            return cand
    return match.p1_id

_THEME_LOGO_CACHE = {}


def _theme_logo_bytes(path, size=256):
    """Thumbnail-sized copy of a theme logo, rendered once and reused. The over hub
    posts it every over, and the source art is full resolution (the ICA logo alone is
    1254px / 2.5 MB), so uploading the file as-is would burn bandwidth each time."""
    key = (path, size)
    if key not in _THEME_LOGO_CACHE:
        im = Image.open(path).convert("RGBA")
        if max(im.size) > size:
            im.thumbnail((size, size), Image.LANCZOS)
        _b = io.BytesIO(); im.save(_b, format="PNG")
        _THEME_LOGO_CACHE[key] = _b.getvalue()
    return io.BytesIO(_THEME_LOGO_CACHE[key])


async def prompt_over_pacing_hub(interaction, match: CricketMatch, open_control=False):
    view = OverControlHubView(match, open_control=open_control)
    embed = render_embed_scoreboard(match)
    channel = interaction.channel if hasattr(interaction, 'channel') else interaction

    controller_id = _overcard_controller_id(match)
    if open_control:
        # 5-min escalation: the bowling side never picked, so hand control to the batter.
        batter_id = _overcard_batter_id(match)
        msg = (f"🏏 <@{batter_id}> **Over Hub (open)** - the bowling side didn't choose in time, "
               f"so you (batting) can now pick how to progress the next 6 deliveries.")
    else:
        msg = f"⚡ <@{controller_id}> **Over Hub** (you're bowling) - How to progress the next 6 deliveries?"
    if getattr(match, "impact_player", False):
        msg += "\n💡 **TIP:** Any player can use the `🔄 Impact Player` button below to make a sub!"

    # Tournament-branded over hub: show the event logo as the embed thumbnail.
    _logo_file = None
    _tid = getattr(match, "tournament_server_id", None)
    if _tid:
        _tv = get_server_tournament(_tid)
        _logo_file = theme_logo_file(_tv)
        if not _logo_file and _tv and _tv.get("tournament_type") == "t20_world_cup":
            _logo_file = "assets/t20_logo.png"

    if _logo_file:
        _fname = os.path.basename(_logo_file)
        embed.set_thumbnail(url=f"attachment://{_fname}")
        # Rendered once per logo; after that the cached bytes need no trip to the render pool.
        _hit = _THEME_LOGO_CACHE.get((_logo_file, 256))
        _logo_buf = io.BytesIO(_hit) if _hit is not None else await run_render(_theme_logo_bytes, _logo_file)
        sent = await channel.send(msg, embed=embed, view=view,
                                  file=discord.File(_logo_buf, filename=_fname))
    else:
        sent = await channel.send(msg, embed=embed, view=view)

    # on_timeout needs the message to edit, and _active_hub tags THIS as the live hub so a
    # stale view (already acted on, or replaced by a newer over's hub) never escalates.
    view.message = sent
    match._active_hub = view

class OverControlHubView(discord.ui.View):
    def __init__(self, match: CricketMatch, open_control=False):
        super().__init__(timeout=300)
        self.match = match
        self.open_control = open_control                    # True once the 5-min lapse hands control to both players
        self.controller_id = _overcard_controller_id(match) # the bowling side - only they pick, until it opens
        self.message = None                                 # set by prompt_over_pacing_hub so on_timeout can edit it

        if getattr(match, "impact_player", False):
            btn = discord.ui.Button(label="🔄 Impact Player", style=discord.ButtonStyle.secondary, row=1, custom_id="impact_btn")
            btn.callback = self.impact_btn
            self.add_item(btn)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.channel.id not in active_games or active_games[interaction.channel.id] != self.match:
            await interaction.response.send_message("❌ This match has been ended.", ephemeral=True)
            return False

        if interaction.data.get("custom_id") == "impact_btn":
            if interaction.user.id in [self.match.p1_id, self.match.p2_id]: return True
            await interaction.response.send_message("❌ You are not playing in this match.", ephemeral=True)
            return False

        manager_id = getattr(self.match, "manager_id", None)
        # Once opened (bowling side idle 5 min), either player or the manager may drive the hub.
        if self.open_control:
            if interaction.user.id in (self.match.p1_id, self.match.p2_id, manager_id):
                return True
            await interaction.response.send_message("❌ You are not playing in this match.", ephemeral=True)
            return False

        # Normal: only the bowling side (or the tournament manager) chooses how the over is played.
        # This also fixes tournament matches where the home team isn't the match-starter/p1 -
        # control follows who is actually bowling, not who opened the match.
        if interaction.user.id == self.controller_id or interaction.user.id == manager_id:
            return True
        await interaction.response.send_message(
            "❌ Only the bowling team picks how this over is played. (Opens to both players if they're idle 5 min.)",
            ephemeral=True)
        return False

    async def on_timeout(self):
        # Only the latest hub for this match may act. A view that was already clicked (each
        # progression button calls self.stop(), which cancels this) or was superseded by a
        # newer over's hub is stale - so guard on _active_hub and do nothing if it's not us.
        if getattr(self.match, "_active_hub", None) is not self:
            return
        ch_id = self.message.channel.id if self.message else None
        if ch_id is None or active_games.get(ch_id) is not self.match:
            return   # match ended / moved on
        try:
            await self.message.edit(view=None)
        except discord.HTTPException:
            pass
        if self.open_control:
            return   # already open and still nobody acted - just retire the dead view
        # First 5-min lapse: the bowling side never chose. Hand control to the batter.
        channel = self.message.channel
        batter_id = _overcard_batter_id(self.match)
        await channel.send(
            f"⏳ <@{self.controller_id}> (bowling) didn't pick within 5 minutes - "
            f"<@{batter_id}> (batting), the Over Hub is now yours.")
        await prompt_over_pacing_hub(channel, self.match, open_control=True)

    def _claim_sim(self) -> bool:
        """Atomically reserve this match's single sim slot. Race-free: there is no await
        between the read and the write, so two near-simultaneous clicks can't both win.
        Returns False if a sim is already running - the caller must then refuse. Without
        this, a double-click starts two sim loops on the same match that interleave their
        balls (an over simmed twice) and one bleeds into the next innings."""
        if getattr(self.match, "_sim_running", False):
            return False
        self.match._sim_running = True
        return True

    @discord.ui.button(label="Play Interactive Over", style=discord.ButtonStyle.success)
    async def play_over(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer()
        await interaction.message.edit(view=None)
        self.stop()   # a pick happened - cancel the 5-min "bowler idle" escalation timer
        self.match.simulation_mode = "interactive"
        innings = self.match.current_innings
        pending = getattr(self.match, '_pending_bowler', None)
        if pending:
            innings.current_bowler = pending
            self.match._pending_bowler = None
            innings.over_log.clear()
            innings.bouncers_in_over = 0; innings.cutters_in_over = 0
            innings.mystery_bowled_this_over = False
        await run_interactive_delivery_sequence(interaction, self.match)
        
    @discord.ui.button(label="Simulate 1 Over", style=discord.ButtonStyle.primary)
    async def sim_over(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not self._claim_sim():
            return await interaction.response.send_message("⏳ A simulation is already running for this match — wait for it to finish.", ephemeral=True)
        try:
            await interaction.response.defer()
            await interaction.message.edit(view=None)
            self.stop()   # a pick happened - cancel the 5-min "bowler idle" escalation timer
            innings = self.match.current_innings
            start_runs = innings.total_runs; start_wkts = innings.wickets

            prev_mode = self.match.simulation_mode
            self.match.simulation_mode = "whole_match"

            # Apply the pre-selected bowler (set in prompt_bowler_then_hub); fall back to AI if missing
            pending = getattr(self.match, '_pending_bowler', None)
            if pending:
                innings.current_bowler = pending
                self.match._pending_bowler = None
                innings.over_log.clear()
                innings.bouncers_in_over = 0; innings.cutters_in_over = 0
                innings.mystery_bowled_this_over = False
            elif not innings.current_bowler:
                new_bowler = get_smart_ai_bowler(innings, self.match.pitch, self.match.weather, self.match.format_overs)
                if not new_bowler:
                    channel = interaction.channel if hasattr(interaction, 'channel') else interaction
                    await channel.send("🚨 **CRITICAL ERROR:** Could not find a valid bowler.")
                    return
                innings.current_bowler = new_bowler
                innings.over_log.clear()
                innings.bouncers_in_over = 0; innings.cutters_in_over = 0
                innings.mystery_bowled_this_over = False

            target_balls = (innings.total_balls // 6 + 1) * 6

            while True:
                max_w = 2 if getattr(self.match, 'is_super_over', False) else 10
                if innings.wickets >= max_w or innings.total_balls >= self.match.max_balls: break
                if self.match.current_innings_num == 2 and innings.total_runs >= getattr(self.match, "target", self.match.innings1.total_runs + 1): break
                if innings.total_balls >= target_balls: break

                execute_ball_math(self.match)

            self.match.simulation_mode = prev_mode

            events_str = ' '.join(innings.over_log) if innings.over_log else "Maiden"
            await interaction.channel.send(f"⏩ **Simulated Over Complete!**\n**Timeline:** {events_str}\n**Yield:** {innings.total_runs - start_runs} Runs, {innings.wickets - start_wkts} Wickets")
            await advance_match_loop(interaction, self.match)
        finally:
            self.match._sim_running = False
        
    @discord.ui.button(label="⏩ Sim Innings", style=discord.ButtonStyle.danger)
    async def sim_innings_fast(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not self._claim_sim():
            return await interaction.response.send_message("⏳ A simulation is already running for this match — wait for it to finish.", ephemeral=True)
        try:
            await interaction.response.defer()
            await interaction.message.edit(view=None)
            self.stop()   # a pick happened - cancel the 5-min "bowler idle" escalation timer
            self.match.simulation_mode = "whole_match"
            self.match.verbose = False
            # _pending_bowler is kept: the sim loop gives the hub-selected bowler the
            # first over (it used to be discarded here, silently handing the over to AI).
            innings = self.match.current_innings
            innings.over_log.clear()
            innings.bouncers_in_over = 0; innings.cutters_in_over = 0
            innings.mystery_bowled_this_over = False
            await loop_current_innings_simulation(interaction, self.match)
        finally:
            self.match._sim_running = False

    @discord.ui.button(label="📋 Sim Innings (Verbose)", style=discord.ButtonStyle.secondary)
    async def sim_innings_verbose(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not self._claim_sim():
            return await interaction.response.send_message("⏳ A simulation is already running for this match — wait for it to finish.", ephemeral=True)
        try:
            await interaction.response.defer()
            await interaction.message.edit(view=None)
            self.stop()   # a pick happened - cancel the 5-min "bowler idle" escalation timer
            self.match.simulation_mode = "whole_match"
            self.match.verbose = True
            # _pending_bowler kept - the selected bowler opens the verbose sim.
            innings = self.match.current_innings
            innings.over_log.clear()
            innings.bouncers_in_over = 0; innings.cutters_in_over = 0
            innings.mystery_bowled_this_over = False
            await loop_current_innings_simulation(interaction, self.match)
        finally:
            self.match._sim_running = False

    @discord.ui.button(label="🎬 Ball-by-Ball", style=discord.ButtonStyle.secondary, row=2)
    async def sim_innings_bbb(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not self._claim_sim():
            return await interaction.response.send_message("⏳ A simulation is already running for this match — wait for it to finish.", ephemeral=True)
        try:
            await interaction.response.defer()
            await interaction.message.edit(view=None)
            self.stop()   # a pick happened - cancel the 5-min "bowler idle" escalation timer
            self.match.simulation_mode = "whole_match"
            self.match.verbose = False              # bbb does its own per-ball rendering
            # _pending_bowler kept - the selected bowler bowls the first broadcast over.
            innings = self.match.current_innings
            innings.over_log.clear()
            innings.bouncers_in_over = 0; innings.cutters_in_over = 0
            innings.mystery_bowled_this_over = False
            await loop_current_innings_bbb(interaction, self.match)
        finally:
            self.match._sim_running = False

    async def impact_btn(self, interaction: discord.Interaction):
        team_id = 1 if interaction.user.id == self.match.p1_id else (2 if interaction.user.id == self.match.p2_id else None)
        if not team_id: return await interaction.response.send_message("❌ You are not playing in this match.", ephemeral=True)
        
        if (team_id == 1 and getattr(self.match, "t1_impact_used", False)) or (team_id == 2 and getattr(self.match, "t2_impact_used", False)):
            return await interaction.response.send_message("❌ You have already used your Impact Player.", ephemeral=True)
            
        subs = self.match.t1_subs if team_id == 1 else self.match.t2_subs
        if not subs: return await interaction.response.send_message("❌ You have no subs available.", ephemeral=True)
            
        await interaction.response.send_message("🔄 **Select your Impact Player Swap:**", view=ImpactPlayerSelectView(self.match, team_id), ephemeral=True)
        
class ActionButton(discord.ui.Button):
    def __init__(self, label, style, row, action_type, disabled=False):
        super().__init__(label=label, style=style, row=row, disabled=disabled)
        self.action_type = action_type
        
    async def callback(self, interaction: discord.Interaction):
        await self.view.process_action(interaction, self.label, self.action_type)

class PaceBowlingView(discord.ui.View):
    def __init__(self, match: CricketMatch):
        super().__init__(timeout=120)
        self.match = match
        self.uid = match.get_bowler_user_id()

        for var in ["Inswing", "Outswing", "Slow", "Fast"]:
            self.add_item(ActionButton(var, discord.ButtonStyle.primary, 0, "var"))

        for length in ["Bouncer", "Full", "Good", "Yorker"]:
            self.add_item(ActionButton(length, discord.ButtonStyle.danger, 1, "len", True))

        for cutter in ["Off Cutter", "Leg Cutter", "Knuckle"]:
            self.add_item(ActionButton(cutter, discord.ButtonStyle.secondary, 2, "cutter"))

        # No Auto Ball in career mode - every delivery is picked by hand.
        if not _is_career_match(match):
            self.add_item(ActionButton("🎲 Auto Ball", discord.ButtonStyle.secondary, 3, "auto"))

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.channel.id not in active_games or active_games[interaction.channel.id] != self.match:
            await interaction.response.send_message("❌ This match has been ended.", ephemeral=True)
            return False
        if interaction.user.id != self.uid and interaction.user.id != getattr(self.match, "manager_id", None):
            await interaction.response.send_message("Not your turn.", ephemeral=True)
            return False
        return True
            
    async def process_action(self, interaction: discord.Interaction, label: str, action_type: str):
        if action_type == "var":
            self.match.temp_variation = label
            for c in self.children:
                if c.row == 0:
                    c.disabled = True
                else:
                    c.disabled = False
            await interaction.response.edit_message(view=self)
            
        elif action_type == "len":
            self.match.current_delivery_selection = f"{self.match.temp_variation} {label}"
            await interaction.response.edit_message(view=None)
            await prompt_batter_shot(interaction.channel, self.match, interaction)

        elif action_type == "cutter":
            self.match.current_delivery_selection = label
            await interaction.response.edit_message(view=None)
            await prompt_batter_shot(interaction.channel, self.match, interaction)

        elif action_type == "auto":
            var    = random.choice(["Inswing", "Outswing", "Fast", "Slow"])
            length = random.choice(["Bouncer", "Full", "Good", "Yorker"])
            self.match.current_delivery_selection = f"{var} {length}"
            self.match.current_shot_selection = ""  # simulation auto-picks
            await interaction.response.edit_message(view=None)
            execute_ball_math(self.match)
            await _send_scoreboard(interaction.channel, self.match, force=True)
            class _D: pass
            d = _D(); d.channel = interaction.channel
            await run_interactive_delivery_sequence(d, self.match)

class SpinBowlingView(discord.ui.View):
    def __init__(self, match: CricketMatch, spin_type: str):
        super().__init__(timeout=120)
        self.match = match
        self.uid = match.get_bowler_user_id()
        
        mystery_used = getattr(match.current_innings, "mystery_bowled_this_over", False)
        
        if spin_type == "off":
            opts = ["Off spin", "Carrom", "Arm ball", "Doosra", "Top spin", "Mystery"]
        else:
            opts = ["Leg spin", "Googly", "Flipper", "Drifter", "Slider", "Mystery"]
            
        for idx, spin in enumerate(opts):
            row = 0 if idx < 3 else 1
            disabled = (spin == "Mystery" and mystery_used)
            self.add_item(ActionButton(spin, discord.ButtonStyle.primary, row, "spin", disabled=disabled))

        # No Auto Ball in career mode - every delivery is picked by hand.
        if not _is_career_match(match):
            self.add_item(ActionButton("🎲 Auto Ball", discord.ButtonStyle.secondary, 2, "auto"))
            
    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.channel.id not in active_games or active_games[interaction.channel.id] != self.match:
            await interaction.response.send_message("❌ This match has been ended.", ephemeral=True)
            return False
        if interaction.user.id != self.uid and interaction.user.id != getattr(self.match, "manager_id", None):
            await interaction.response.send_message("Not your turn.", ephemeral=True)
            return False
        return True
        
    async def process_action(self, interaction: discord.Interaction, label: str, action_type: str):
        if action_type == "auto":
            innings = self.match.current_innings
            role = innings.current_bowler.get("role", "") if innings.current_bowler else ""
            if "Off" in role:
                opts = ["Off spin", "Carrom", "Arm ball", "Doosra", "Top spin"]
            else:
                opts = ["Leg spin", "Googly", "Flipper", "Drifter", "Slider"]
            self.match.current_delivery_selection = random.choice(opts)
            self.match.current_shot_selection = ""
            await interaction.response.edit_message(view=None)
            execute_ball_math(self.match)
            await _send_scoreboard(interaction.channel, self.match, force=True)
            class _D: pass
            d = _D(); d.channel = interaction.channel
            await run_interactive_delivery_sequence(d, self.match)
            return
        if label == "Mystery":
            self.match.current_innings.mystery_bowled_this_over = True
        self.match.current_delivery_selection = label
        await interaction.response.edit_message(view=None)
        await prompt_batter_shot(interaction.channel, self.match, interaction)

class BattingView(discord.ui.View):
    def __init__(self, match: CricketMatch):
        super().__init__(timeout=120)
        self.match = match
        self.uid = match.get_striker_user_id()
        
        shots = [
            ("Drive", discord.ButtonStyle.primary, 0),
            ("Cut", discord.ButtonStyle.primary, 0),
            ("Pull", discord.ButtonStyle.success, 0),
            ("Flick", discord.ButtonStyle.success, 0),
            ("Loft", discord.ButtonStyle.danger, 1),
            ("Sweep", discord.ButtonStyle.danger, 1),
            ("Scoop", discord.ButtonStyle.danger, 1),
            ("Block", discord.ButtonStyle.secondary, 1),
            ("Leave", discord.ButtonStyle.secondary, 1)
        ]
        for label, style, row in shots:
            self.add_item(ActionButton(label, style, row, "shot"))
            
    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.channel.id not in active_games or active_games[interaction.channel.id] != self.match:
            await interaction.response.send_message("❌ This match has been ended.", ephemeral=True)
            return False
        if interaction.user.id != self.uid and interaction.user.id != getattr(self.match, "manager_id", None):
            await interaction.response.send_message("Not your turn.", ephemeral=True)
            return False
        return True
        
    async def process_action(self, interaction: discord.Interaction, label: str, action_type: str):
        if getattr(self, "processed", False): return
        self.processed = True
        self.match.current_shot_selection = label
        await interaction.response.edit_message(view=None)

        execute_ball_math(self.match)

        if getattr(self.match, "wide_extra_msg", ""):
            await interaction.channel.send(self.match.wide_extra_msg)
            self.match.wide_extra_msg = ""

        if getattr(self.match, "pending_drs", False):
            self.match.pending_drs = False
            # Career: no budget left means no review to offer - the batter walks.
            if _is_career_match(self.match) and career_drs is not None:
                if not career_drs.can_review(self.match, "batting"):
                    await interaction.channel.send(
                        f"🚨 **{self.match.drs_dismissal.upper()} GIVEN!** — no reviews left, the batter has to walk.")
                    if getattr(self.match, "pending_next_batter", False) and not _innings_is_over(self.match):
                        self.match.pending_next_batter = False
                        await _send_wicket_summary(interaction.channel, self.match)
                        await prompt_next_batter(interaction, self.match)
                        return
                    await run_interactive_delivery_sequence(interaction, self.match)
                    return
                left = career_drs.reviews_left(self.match, "batting")
                prompt = (f"🚨 **{self.match.drs_dismissal.upper()} GIVEN!**\n"
                          f"<@{self.uid}> — 20 seconds to review  ·  **{left}** review(s) left")
            else:
                prompt = (f"🚨 **{self.match.drs_dismissal.upper()} GIVEN!**\n"
                          f"<@{self.uid}>, you have 20 seconds to take a review.")
            msg = await interaction.channel.send(prompt, view=None)
            view = DRSView(self.match, interaction)
            view.message = msg
            await msg.edit(view=view)
            return
            
        # A catch or run-out goes to the assigned fielder before the match moves on.
        if await _maybe_fielding_chance(interaction.channel, self.match, interaction):
            return

        if getattr(self.match, "pending_next_batter", False) and not _innings_is_over(self.match):
            self.match.pending_next_batter = False
            await _send_scoreboard(interaction.channel, self.match, force=True)
            await _send_wicket_summary(interaction.channel, self.match)
            await prompt_next_batter(interaction, self.match)
            return

        await _send_scoreboard(interaction.channel, self.match, force=True)
        await run_interactive_delivery_sequence(interaction, self.match)

class DRSView(discord.ui.View):
    def __init__(self, match: CricketMatch, origin_inter: discord.Interaction):
        super().__init__(timeout=20)
        self.match = match
        self.origin_inter = origin_inter
        self.processed = False
        
    async def on_timeout(self):
        if self.processed: return
        self.processed = True
        try:
            await self.message.edit(view=None)
            await self.message.channel.send("⏱️ **DRS Timer Expired.** The batter accepts the decision and walks.")
            if getattr(self.match, "pending_next_batter", False) and not _innings_is_over(self.match):
                self.match.pending_next_batter = False
                await _send_scoreboard(self.message.channel, self.match, force=True)
                await _send_wicket_summary(self.message.channel, self.match)
                await prompt_next_batter(self.origin_inter, self.match)
                return
            await _send_scoreboard(self.message.channel, self.match, force=True)
            await run_interactive_delivery_sequence(self.origin_inter, self.match)
        except: pass

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.channel.id not in active_games or active_games[interaction.channel.id] != self.match:
            await interaction.response.send_message("❌ This match has been ended.", ephemeral=True)
            return False
        uid = self.match.batting_first_id if self.match.current_innings_num == 1 else self.match.bowling_first_id
        if interaction.user.id != uid and interaction.user.id != getattr(self.match, "manager_id", None):
            await interaction.response.send_message("Only the batting team can review.", ephemeral=True)
            return False
        return True
        
    @discord.ui.button(label="T (Review)", style=discord.ButtonStyle.primary, emoji="📺")
    async def btn_review(self, interaction: discord.Interaction, button: discord.ui.Button):
        if self.processed: return
        self.processed = True
        await interaction.response.defer()
        await self.message.edit(view=None)
        is_caught_behind = getattr(self.match, "drs_dismissal", "") == "Caught Behind"

        # Career matches use the real adjudication: budget, ball tracking, an
        # umpire's-call band and a clip. Every other match keeps the old flat roll.
        if _is_career_match(self.match) and career_drs is not None:
            await _run_career_review(interaction.channel, self.match, "batting")
            if getattr(self.match, "pending_next_batter", False) and not _innings_is_over(self.match):
                self.match.pending_next_batter = False
                await _send_scoreboard(interaction.channel, self.match, force=True)
                await _send_wicket_summary(interaction.channel, self.match)
                await prompt_next_batter(interaction, self.match)
                return
            await run_interactive_delivery_sequence(self.origin_inter, self.match)
            return

        if random.random() < 0.35:
            if is_caught_behind:
                await interaction.channel.send("📺 **DRS REVIEW:** Hot Spot check... Snickometer flat! **NO EDGE — DECISION OVERTURNED!** 🟢")
            else:
                await interaction.channel.send("📺 **DRS REVIEW:** Pitching... Impact... Wickets Missing! **DECISION OVERTURNED!** 🟢")
            innings = self.match.current_innings
            innings.wickets -= 1

            if getattr(self.match, "pending_next_batter", False) and not _innings_is_over(self.match):
                self.match.pending_next_batter = False
                # No replacement was promoted yet - the reprieved batter still holds
                # his crease end (after a last-ball wicket the end-change moved him to
                # the non-striker end; that's where he belongs for the new over).
            else:
                innings.next_batter_idx -= 1
                _nb = innings.next_batter_idx
                # Un-promote the auto-promoted new man from whichever end he took
                # if the over ended after the wicket, the end-change parked him at
                # the NON-striker end (blindly restoring the striker would point both
                # ends at the same batter and kill strike rotation).
                if innings.current_striker_idx == _nb:
                    innings.current_striker_idx = self.match.prev_striker_idx
                elif innings.current_non_striker_idx == _nb:
                    innings.current_non_striker_idx = self.match.prev_striker_idx
            innings.batting_stats[innings.batting_team["players"][self.match.prev_striker_idx]["name"]].dismissal = "not out"
            innings.bowling_stats[innings.current_bowler["name"]].wickets_taken -= 1
            if innings.over_log and innings.over_log[-1] == "<:wicket:1520143043683156051>":
                innings.over_log[-1] = "<:0run:1520141253604544633>"
            self.match.last_commentary += "\n📺 **DRS:** Decision Overturned (Not Out)."
        else:
            if is_caught_behind:
                await interaction.channel.send("📺 **DRS REVIEW:** Hot Spot: Clear Edge! Snickometer spike confirmed! **UMPIRING DECISION UPHELD!** 🔴")
            else:
                await interaction.channel.send("📺 **DRS REVIEW:** Three Reds! **UMPIRING DECISION UPHELD!** 🔴")
            self.match.last_commentary += "\n📺 **DRS:** Decision Upheld (Out)."
            if getattr(self.match, "pending_next_batter", False) and not _innings_is_over(self.match):
                self.match.pending_next_batter = False
                await _send_scoreboard(interaction.channel, self.match, force=True)
                await _send_wicket_summary(interaction.channel, self.match)
                await prompt_next_batter(interaction, self.match)
                return
        await _send_scoreboard(interaction.channel, self.match, force=True)
        await run_interactive_delivery_sequence(self.origin_inter, self.match)
        
    @discord.ui.button(label="Walk Away", style=discord.ButtonStyle.secondary)
    async def btn_walk(self, interaction: discord.Interaction, button: discord.ui.Button):
        if self.processed: return
        self.processed = True
        await interaction.response.defer()
        await self.message.edit(view=None)
        await interaction.channel.send("🚶 Batter accepts the decision and walks off.")
        if getattr(self.match, "pending_next_batter", False) and not _innings_is_over(self.match):
            self.match.pending_next_batter = False
            await _send_scoreboard(interaction.channel, self.match, force=True)
            await _send_wicket_summary(interaction.channel, self.match)
            await prompt_next_batter(interaction, self.match)
            return
        await _send_scoreboard(interaction.channel, self.match, force=True)
        await run_interactive_delivery_sequence(self.origin_inter, self.match)

def _end_career_broadcast(channel_id):
    """Drop the live-card session for a channel: frees the pinned-message handle and
    resets the per-match replay budget so the next match starts clean."""
    if career_live is not None and channel_id is not None:
        try:
            career_live.end(channel_id)
        except Exception:
            pass


def _career_result_line(match):
    """Plain result sentence for the career result graphic."""
    i1, i2 = match.innings1, match.innings2
    if not (i1 and i2):
        return None
    tb = getattr(match, "tiebreak_winner_name", None)
    if tb:
        return f"{tb} won the Super Over"
    if i2.total_runs > i1.total_runs:
        return f"{i2.batting_team['name']} won by {_match_max_wickets(match) - i2.wickets} wickets"
    if i1.total_runs > i2.total_runs:
        return f"{i1.batting_team['name']} won by {i1.total_runs - i2.total_runs} runs"
    return "Match tied"


def _career_summary_image(match, final=False):
    """Broadcast innings-break / full-time graphic for career matches.

    Returns None for every other match, so tournaments keep their own themed
    scorecards and this stays a career-only change.
    """
    if career_live is None or not CAREER_GUI_ENABLED or not _is_career_match(match):
        return None
    try:
        from career import snapshot as _snap
        from career.ui import broadcast as _bc
        if final:
            potm = None
            try:
                potm = get_player_of_the_match(match)
            except Exception:
                pass
            state = _snap.build_scorecard_state(match, result=_career_result_line(match), potm=potm)
            return _bc.render_result(state)
        state = _snap.build_scorecard_state(match)
        state["innings"] = state["innings"][:1]
        state["target"] = match.innings1.total_runs + 1
        return _bc.render_innings_break(state)
    except Exception as e:
        print(f"career summary image failed, using the standard scoreboard: {e}")
        return None


async def _send_scoreboard(channel, match, force=False):
    """Post the scoreboard for a match.

    Career matches carry the broadcast card on the next prompt message instead
    (see _career_turn), so this is a no-op for them unless the graphics layer has
    degraded. Every other match keeps the classic text embed, unchanged.
    """
    if career_live is not None and CAREER_GUI_ENABLED and _is_career_match(match):
        # Posting a card here as well as on the prompt is what produced the wall
        # of stacked scoreboards players had to scroll past.
        if not career_live.is_degraded(channel):
            return
    await channel.send(embed=render_embed_scoreboard(match))


async def _send_wicket_summary(channel, match):
    """Wicket card. Suppressed for career matches - the dismissal already shows in
    the last-ball banner on the live graphic, and an extra embed here is exactly
    the interstitial text the broadcast feed is meant to avoid."""
    if career_live is not None and CAREER_GUI_ENABLED and _is_career_match(match):
        if not career_live.is_degraded(channel):
            return
    await channel.send(embed=render_wicket_summary(match))


class FieldingView(discord.ui.View):
    """The catch / run-out prompt for the fielder the chance fell to.

    On a drop the wicket has to be taken back off the scoreboard - the engine
    already applied it. That rewind is career/drs.undo_wicket, reused rather than
    reimplemented so there is only ever one version of it.
    """

    def __init__(self, match, chance, origin_inter):
        super().__init__(timeout=25)
        self.match = match
        self.chance = chance
        self.origin_inter = origin_inter
        self.processed = False
        self.message = None
        actions = (career_fielding.CATCH_ACTIONS if chance["kind"] == "catch"
                   else career_fielding.THROW_ACTIONS)
        for key, meta in actions.items():
            self.add_item(_FieldButton(key, meta))

    async def interaction_check(self, interaction):
        if interaction.channel.id not in active_games or active_games[interaction.channel.id] != self.match:
            await interaction.response.send_message("❌ This match has been ended.", ephemeral=True)
            return False
        owner = self.chance.get("owner_id")
        if owner and interaction.user.id != owner and interaction.user.id != getattr(self.match, "manager_id", None):
            await interaction.response.send_message(
                f"Only **{self.chance['fielder']}** can take this one.", ephemeral=True)
            return False
        return True

    async def on_timeout(self):
        if self.processed:
            return
        # Nobody reacted - a fielder who never moves takes the safe option.
        await self.finish(None, "steady" if self.chance["kind"] == "catch" else "keeper")

    async def finish(self, interaction, action):
        if self.processed:
            return
        self.processed = True
        channel = self.message.channel if self.message else interaction.channel
        try:
            await self.message.edit(view=None)
        except Exception:
            pass
        await _resolve_fielding(channel, self.match, self.chance, action, self.origin_inter)


class _FieldButton(discord.ui.Button):
    def __init__(self, key, meta):
        super().__init__(label=meta["label"], emoji=meta.get("emoji"),
                         style=discord.ButtonStyle.primary)
        self.key = key

    async def callback(self, interaction):
        await interaction.response.defer()
        await self.view.finish(interaction, self.key)


async def _resolve_fielding(channel, match, chance, action, origin_inter):
    """Roll the chance, apply it, and hand control back to the match."""
    rec = getattr(match, "last_ball", None) or {}
    verdict = career_fielding.resolve(chance["kind"], chance.get("player"), rec, action)

    owner = chance.get("owner_id")
    if owner and _CAREER_OK:
        career = CM.get_career(owner)
        if career:
            try:
                career_fielding.credit(career, verdict)
                CM.async_save_career(career)
            except Exception as e:
                print(f"fielding credit failed: {e}")

    icon = "🟢" if verdict["success"] else "🔴"
    await channel.send(f"{icon} **{verdict['headline']}** — {chance['fielder']}: {verdict['detail']}")

    if not verdict["success"]:
        # The chance went down: undo the wicket the engine recorded. A dropped
        # catch also means the batter keeps whatever the shot was worth, which the
        # engine did not award because it recorded a dismissal instead.
        try:
            career_drs.undo_wicket(match)
            if chance["kind"] == "catch":
                _award_dropped_runs(match, rec)
        except Exception as e:
            print(f"fielding rewind failed: {e}")
        match.pending_next_batter = False

    if getattr(match, "pending_next_batter", False) and not _innings_is_over(match):
        match.pending_next_batter = False
        await _send_wicket_summary(channel, match)
        await prompt_next_batter(origin_inter, match)
        return
    await run_interactive_delivery_sequence(origin_inter, match)


def _award_dropped_runs(match, rec):
    """A dropped catch is not a dot ball - they run.

    Kept small on purpose (1 or 2, or a boundary if it was smashed): this is
    career-side bookkeeping on top of a ball the engine already resolved, not a
    second scoring model.
    """
    innings = match.current_innings
    if not innings:
        return
    runs = 4 if rec.get("runs_off_bat", 0) >= 4 else random.choice([0, 1, 1, 2])
    if not runs:
        return
    striker_idx = getattr(match, "prev_striker_idx", innings.current_striker_idx)
    players = innings.batting_team["players"]
    if striker_idx >= len(players):
        return
    name = players[striker_idx]["name"]
    st = innings.batting_stats.get(name)
    if not st:
        return
    innings.total_runs += runs
    innings.partnership_runs += runs
    st.runs_scored += runs
    if innings.current_bowler:
        innings.bowling_stats[innings.current_bowler["name"]].runs_conceded += runs
    if runs == 4:
        st.fours = getattr(st, "fours", 0) + 1
    if rec is not None:
        rec["runs_off_bat"] = runs
        rec["outcome_text"] = f"Dropped — {runs} run(s)"


async def _maybe_fielding_chance(channel, match, origin_inter):
    """Offer the fielding prompt if this ball created a chance. True if it did."""
    if career_fielding is None or not _is_career_match(match):
        return False
    try:
        chance = career_fielding.opportunity(match, getattr(match, "last_ball", None))
    except Exception as e:
        print(f"fielding opportunity failed: {e}")
        return False
    if not chance:
        return False

    rec = getattr(match, "last_ball", None) or {}
    owner = chance.get("owner_id")

    # A bot fielder decides for itself. Prompting one would hang the match waiting
    # on a click that can never come.
    if owner is None or _is_bot_uid(owner):
        action = career_fielding.ai_action(chance["kind"], chance.get("player"), rec)
        await _resolve_fielding(channel, match, chance, action, origin_inter)
        return True

    kind_txt = ("🧤 **CATCH!**" if chance["kind"] == "catch" else "🎯 **RUN OUT CHANCE!**")
    prompt = (f"{kind_txt} It goes to **{chance['fielder']}**.\n"
              f"<@{owner}> 25 seconds — how do you take it?")
    view = FieldingView(match, chance, origin_inter)
    msg = await channel.send(prompt, view=view)
    view.message = msg
    return True


async def _run_career_review(channel, match, side):
    """Adjudicate one career review: verdict, ball-tracking clip, state rewind.

    Shared by the human view and the AI path, which previously carried two copies
    of the rewind logic that had to be kept in step by hand.
    """
    rec = getattr(match, "last_ball", None) or {}
    dismissal = getattr(match, "drs_dismissal", "") or rec.get("dismissal") or "LBW"
    verdict = career_drs.adjudicate(rec, dismissal, side)
    overturned = career_drs.settle(match, verdict, side)

    if career_live is not None and CAREER_GUI_ENABLED:
        try:
            await career_live.drs_clip(channel, match, verdict)
        except Exception as e:
            print(f"career drs clip failed: {e}")

    left = career_drs.reviews_left(match, side)
    icon = "🟢" if overturned else ("🟡" if verdict["decision"] == "UMPIRE'S CALL" else "🔴")
    await channel.send(
        f"📺 **DRS — {verdict['decision']}** {icon}\n"
        f"{verdict['summary']}  ·  *{side} reviews left: {left}*")

    match.last_commentary = (getattr(match, "last_commentary", "") or "") + \
        f"\n📺 **DRS:** {verdict['decision']}."
    return verdict


async def _career_turn(channel, match, prompt, view):
    """One message per turn: the ball that just happened, the live card, the buttons.

    Career matches used to emit up to five messages a ball (commentary, wide
    notice, scoreboard, prompt), which buried the card and made the channel
    unreadable. This collapses a turn into a single prompt message carrying the
    graphic, and leaves each completed over's card behind as that over's record.
    """
    if career_drs is not None and _is_career_match(match):
        # Keeps match.drs_reviews live (and reset at each innings) so the review
        # pips on the card are always accurate.
        try:
            career_drs.ensure_budget(match)
        except Exception:
            pass
    if career_live is not None and CAREER_GUI_ENABLED and _is_career_match(match):
        try:
            return await career_live.turn(channel, match, prompt, view)
        except Exception as e:
            print(f"career turn failed, using a plain prompt: {e}")
    return await channel.send(prompt, view=view)


async def _send_career_commentary(channel, match):
    """Career matches: post the last ball's commentary as a plain line, just above
    the next selection prompt (kept out of the scoreboard embed)."""
    if not (getattr(match, "is_club", False) or getattr(match, "is_debut", False) or getattr(match, "is_scenario", False)):
        return
    comm = getattr(match, "last_commentary", "") or ""
    # Dedupe: this is called once before the bowling prompt and once before the shot
    # prompt of the SAME ball - only post a given line once (fixes double commentary).
    if comm and comm == getattr(match, "_last_shown_commentary", None):
        return
    if comm and "initial" not in comm.lower():
        match._last_shown_commentary = comm
        try:
            await channel.send(f"🎙️ {comm}")
        except Exception:
            pass


def _innings_is_over(match) -> bool:
    """True when the current innings has actually finished.

    The engine sets `pending_next_batter` on EVERY wicket, including the one that
    ends the innings - so the wicket paths would ask the captain to send in a new
    batter, and that prompt landed before (or instead of) the innings scorecard.
    Checking this first is what stops that.
    """
    innings = match.current_innings
    if innings is None:
        return False
    if innings.wickets >= _match_max_wickets(match) or innings.total_balls >= match.max_balls:
        return True
    if getattr(match, "is_scenario", False) and innings.total_runs >= getattr(match, "scenario_target", 10**9):
        return True
    if match.current_innings_num == 2 and innings.total_runs >= getattr(
            match, "target", match.innings1.total_runs + 1):
        return True
    return False


async def run_interactive_delivery_sequence(interaction, match: CricketMatch):
    if _innings_is_over(match):
        await handle_innings_end(interaction, match)
        return
    innings = match.current_innings

    if getattr(match, "over_completed", False):
        match.over_completed = False
        await prompt_bowler_then_hub(interaction, match)
        return
        
    channel = interaction.channel if hasattr(interaction, 'channel') else interaction
    
    if (match.is_ai_game and match.get_bowler_user_id() == match.p2_id) or _bowler_is_bot(match):
        role = innings.current_bowler["role"]
        
        if "Spin" in role:
            if "Off" in role:
                opts = ["Off spin", "Carrom", "Arm ball", "Doosra", "Top spin", "Mystery"]
            else:
                opts = ["Leg spin", "Googly", "Flipper", "Drifter", "Slider", "Mystery"]
            if getattr(innings, "mystery_bowled_this_over", False):
                opts.remove("Mystery")
            match.current_delivery_selection = random.choice(opts)
            if match.current_delivery_selection == "Mystery":
                innings.mystery_bowled_this_over = True
        else:
            var = random.choice(['Inswing', 'Outswing', 'Fast', 'Slow'])
            length = random.choice(['Bouncer', 'Full', 'Good', 'Yorker'])
            match.current_delivery_selection = f"{var} {length}"
            
        await prompt_batter_shot(channel, match)
    else:
        role = innings.current_bowler["role"]
        if "Spin" in role:
            spin_type = "off" if "Off" in role else "leg"
            title = "Off-Spin" if spin_type == "off" else "Leg-Spin"
            view = SpinBowlingView(match, spin_type)
        else:
            title, view = "Pace", PaceBowlingView(match)

        if _is_career_match(match):
            fh = "  ·  🛡️ **FREE HIT**" if getattr(match, "free_hit", False) else ""
            await _career_turn(
                channel, match,
                f"🎯 <@{match.get_bowler_user_id()}> **{innings.current_bowler['name']}** — "
                f"pick your {title.lower()} variation{fh}", view)
        else:
            free_hit_notice = "\n🛡️ **FREE HIT BALL!** Batter cannot be dismissed (except run out)!" if getattr(match, "free_hit", False) else ""
            await _send_career_commentary(channel, match)
            await channel.send(f"🔮 <@{match.get_bowler_user_id()}> (**{innings.current_bowler['name']}**), select your {title} Variation:{free_hit_notice}", view=view)

async def prompt_batter_shot(channel, match: CricketMatch, prev=None):
    if (match.is_ai_game and match.get_striker_user_id() == match.p2_id) or _striker_is_bot(match):
        execute_ball_math(match)
            
        if getattr(match, "pending_drs", False):
            match.pending_drs = False
            # Career: one shared adjudication path, and the AI decides on the
            # tracking data plus its remaining budget rather than a flat roll.
            if _is_career_match(match) and career_drs is not None:
                _rec = getattr(match, "last_ball", None) or {}
                _dis = getattr(match, "drs_dismissal", "") or "LBW"
                if career_drs.ai_should_review(match, _rec, _dis, "batting"):
                    await channel.send("📺 **Review!** The batting side goes upstairs.")
                    await _run_career_review(channel, match, "batting")
                else:
                    await channel.send("🚶 No review — the batter walks off.")
            elif random.random() < 0.4:
                await channel.send("📺 **AI has opted for a DRS Review!**")
                await asyncio.sleep(2)
                is_caught_behind = getattr(match, "drs_dismissal", "") == "Caught Behind"
                if random.random() < 0.35:
                    if is_caught_behind:
                        await channel.send("📺 **DRS REVIEW:** Hot Spot check... Snickometer flat! **NO EDGE — DECISION OVERTURNED!** 🟢")
                    else:
                        await channel.send("📺 **DRS REVIEW:** Pitching... Impact... Wickets Missing! **DECISION OVERTURNED!** 🟢")
                    innings = match.current_innings
                    innings.wickets -= 1
                    if getattr(match, "pending_next_batter", False) and not _innings_is_over(match):
                        match.pending_next_batter = False
                        # reprieved batter still holds his crease end (see DRS view note)
                    else:
                        innings.next_batter_idx -= 1
                        _nb = innings.next_batter_idx
                        # un-promote the new man from whichever end he took (after a
                        # last-ball wicket the end-change parked him at the non-striker end)
                        if innings.current_striker_idx == _nb:
                            innings.current_striker_idx = match.prev_striker_idx
                        elif innings.current_non_striker_idx == _nb:
                            innings.current_non_striker_idx = match.prev_striker_idx
                    innings.batting_stats[innings.batting_team["players"][match.prev_striker_idx]["name"]].dismissal = "not out"
                    innings.bowling_stats[innings.current_bowler["name"]].wickets_taken -= 1
                    if innings.over_log and innings.over_log[-1] == "<:wicket:1520143043683156051>":
                        innings.over_log[-1] = "<:0run:1520141253604544633>"
                    match.last_commentary += "\n📺 **DRS:** Decision Overturned (Not Out)."
                else:
                    if is_caught_behind:
                        await channel.send("📺 **DRS REVIEW:** Hot Spot: Clear Edge! Snickometer spike confirmed! **UMPIRING DECISION UPHELD!** 🔴")
                    else:
                        await channel.send("📺 **DRS REVIEW:** Three Reds! **UMPIRING DECISION UPHELD!** 🔴")
                    match.last_commentary += "\n📺 **DRS:** Decision Upheld (Out)."
            else:
                await channel.send("🚶 AI Batter accepts the decision and walks off.")

        # A bot-faced ball gets its own card, paced so the feed can be followed.
        # Without this the card only refreshed at the next human prompt, so several
        # bot deliveries appeared to land at once.
        if career_live is not None and CAREER_GUI_ENABLED and _is_career_match(match):
            try:
                await career_live.ball_card(channel, match)
            except Exception as _bc_err:
                print(f"career ball card failed: {_bc_err}")
        else:
            await _send_scoreboard(channel, match, force=True)

        class Dummy: pass
        d = Dummy()
        d.channel = channel

        # A bot-faced ball can still produce a chance for a HUMAN fielder.
        if await _maybe_fielding_chance(channel, match, d):
            return

        # A BOT batter can be dismissed too. In club matches (is_ai_game False) the engine
        # sets pending_next_batter instead of auto-advancing, so we MUST hand off to the
        # next-batter flow here - otherwise the dismissed bot keeps facing balls and the
        # captain is never asked to send a replacement.
        if getattr(match, "pending_next_batter", False) and not _innings_is_over(match):
            match.pending_next_batter = False
            await _send_wicket_summary(channel, match)
            await prompt_next_batter(d, match)
            return

        await run_interactive_delivery_sequence(d, match)
    else:
        # Failsafe clamp to prevent IndexError edge cases
        if match.current_innings.current_striker_idx >= len(match.current_innings.batting_team["players"]):
            match.current_innings.current_striker_idx = len(match.current_innings.batting_team["players"]) - 1
            
        sn = match.current_innings.batting_team["players"][match.current_innings.current_striker_idx]["name"]
        view = BattingView(match)
        if _is_career_match(match):
            fh = "  ·  🛡️ **FREE HIT** (only a run out can dismiss you)" if getattr(match, "free_hit", False) else ""
            await _career_turn(
                channel, match,
                f"🏏 <@{match.get_striker_user_id()}> **{sn}** — "
                f"**{match.current_delivery_selection}** incoming, pick your shot{fh}", view)
        else:
            free_hit_notice = "\n🛡️ **FREE HIT!** You cannot be dismissed (except run out)!" if getattr(match, "free_hit", False) else ""
            await _send_career_commentary(channel, match)
            await channel.send(f"⚔️ <@{match.get_striker_user_id()}> (**{sn}**)\n🚨 The bowler bowled a **{match.current_delivery_selection}**!{free_hit_notice}\nSelect your shot:", view=view)


def _bind_later_names():
    """Called by cricverse/__init__.py once every module has loaded: these
    names are defined in modules later in the load order."""
    global ImpactPlayerSelectView, handle_debut_end, handle_scenario_end
    from cricverse.career_matches import handle_debut_end, handle_scenario_end
    from cricverse.help import ImpactPlayerSelectView
