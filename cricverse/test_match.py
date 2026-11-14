"""Interactive Test matches, /simulatematch and tournament match start."""
import discord
import random
import asyncio
from engine.test_simulation import (
    TestMatch as TestMatchObj, simulate_session as _test_sim_session,
    simulate_innings as _test_sim_innings, simulate_match as _test_sim_match,
    simulate_one_over_verbose as _test_sim_one_over_verbose,
    simulate_one_ball_interactive as _test_sim_one_ball,
    prepare_over_interactive as _test_prepare_over,
)
from league.tournament_manager import (
    get_server_tournament, save_tournament, generate_t20wc_match_banner,
    assign_tournament_conditions,
)
from core.subscription_manager import (
    check_potential_quota, is_channel_restricted, apply_server_overrides,
)
from core.owners import ADMIN_DISCORD_ID
from cricverse.state import (
    active_drafts, active_games, active_setups, active_test_matches, bot, draft_players,
    draft_tasks, setup_states,
)
from cricverse.guards import (
    CONTROL_DENIED, _channel_busy_msg, _channel_has_activity, _may_control_channel,
    channel_activity, channel_started,
)
from cricverse.views.over_hub import _end_career_broadcast
from cricverse.views.setup import (
    FormatSelectView, MatchSetupState, proceed_to_conditions, with_captain,
)
from cricverse.slash_match import (
    TestMultipleOversModal, _render_test_innings_embed, _render_test_session_embed,
    _test_finish_match, _test_post_innings_logic, _test_take_snapshot, render_test_embed,
)
from core.render_pool import run_render



# Interactive over-by-over mode
#
# Flow per over:
# 1. TestInteractiveBowlerSelectView - pick who bowls
# 2. TestInteractiveDeliveryView - pick delivery type (each ball)
# 3. TestInteractiveShotView - pick shot (each ball) -> execute -> show result
#   After over: loop back to step 1.

async def _test_ia_start_over(channel, match: TestMatchObj, channel_id: int):
    """Show bowler-select for the next over, or handle innings/match end."""
    innings = match.current_innings
    if innings.is_complete:
        _test_post_innings_logic(match)
        if match.result or match.day > 5:
            return await _test_finish_match(match, channel_id, channel)
        return await _test_ia_start_over(channel, match, channel_id)

    # AI auto-selects its own bowler
    if _test_ai_bowling(match):
        prev_nm = innings.prev_bowler["name"] if innings.prev_bowler else None
        candidates = [p for p in innings.bowling_team["players"]
                      if ("Bowler" in p["role"] or "All-Rounder" in p["role"])
                      and p["name"] != prev_nm]
        if not candidates:
            candidates = [p for p in innings.bowling_team["players"]
                          if "Bowler" in p["role"] or "All-Rounder" in p["role"]]
        if candidates:
            _test_prepare_over(match, random.choice(candidates)["name"])
        innings.over_log = []
        return await _test_ia_show_delivery(channel, match, channel_id)

    ov_num   = innings.total_balls // 6 + 1
    prev_nm  = innings.prev_bowler["name"] if innings.prev_bowler else None
    bowlers  = [p for p in innings.bowling_team["players"]
                if ("Bowler" in p["role"] or "All-Rounder" in p["role"])
                and p["name"] != prev_nm]
    if not bowlers:
        bowlers = [p for p in innings.bowling_team["players"]
                   if "Bowler" in p["role"] or "All-Rounder" in p["role"]]

    options = []
    for p in bowlers[:25]:
        st  = innings.bowling_stats[p["name"]]
        ovs = f"{st.balls_bowled // 6}.{st.balls_bowled % 6}"
        options.append(discord.SelectOption(
            label=p["name"],
            value=p["name"],
            description=f"{ovs} ov · {st.runs_conceded}r · {st.wickets_taken}w",
        ))

    striker = innings.batting_team["players"][innings.current_striker_idx]
    sess_name = "Morning" if match.session == 1 else ("Afternoon" if match.session == 2 else "Evening")
    embed = discord.Embed(
        title=f"🎳 Over {ov_num} — Select Bowler",
        description=(
            f"**{innings.bowling_team['name']}** bowling to **{innings.batting_team['name']}**\n"
            f"Striker: **{striker['name']}**"
        ),
        color=0x2c3e50,
    )
    embed.add_field(
        name="Score",
        value=f"**{innings.total_runs}/{innings.wickets}** ({innings.overs_str} ov)  "
              f"Day {match.day} · {sess_name}",
        inline=False,
    )
    _owner = _test_bowling_owner(match)
    _ping = f"<@{_owner}> 🎳 your over — pick your bowler:" if _owner else None
    await channel.send(content=_ping, embed=embed, view=TestInteractiveBowlerSelectView(match, channel_id, options))


async def _test_ia_show_delivery(channel, match: TestMatchObj, channel_id: int):
    """Show delivery-type buttons for the current ball (AI auto-picks if bowling)."""
    innings = match.current_innings
    bowler  = innings.current_bowler
    striker = innings.batting_team["players"][innings.current_striker_idx]

    # AI auto-selects its delivery
    if _test_ai_bowling(match):
        role = bowler.get("role", "")
        if "Spin" in role:
            if "Off" in role:
                opts = ["Off spin", "Carrom", "Arm ball", "Doosra", "Top spin", "Mystery"]
            else:
                opts = ["Leg spin", "Googly", "Flipper", "Drifter", "Slider", "Mystery"]
            if getattr(innings, "mystery_bowled_this_over", False):
                opts = [o for o in opts if o != "Mystery"]
            delivery = random.choice(opts)
            if delivery == "Mystery":
                innings.mystery_bowled_this_over = True
        else:
            if random.random() < 0.08:
                delivery = random.choice(["Off Cutter", "Leg Cutter", "Knuckle"])
            else:
                var    = random.choice(["Inswing", "Outswing", "Seam", "Fast", "Slow"])
                length = random.choice(["Bouncer", "Full", "Good length", "Yorker", "Short"])
                delivery = f"{var} {length}"
        match.current_delivery_selection = delivery
        return await _test_ia_show_shot(channel, match, channel_id, delivery)

    ball_in_ov = innings.total_balls % 6 + 1
    ov_num     = innings.total_balls // 6 + 1
    embed = discord.Embed(
        title=f"🏏 Over {ov_num}, Ball {ball_in_ov}",
        description=(
            f"**{bowler['name']}** bowling to **{striker['name']}**\n"
            f"Score: **{innings.total_runs}/{innings.wickets}** ({innings.overs_str} ov)"
        ),
        color=0x1a252f,
    )
    is_spin = "Spin" in bowler["role"]
    _owner = _test_bowling_owner(match)
    _ping = f"<@{_owner}> 🔮 (**{bowler['name']}**) — choose your delivery:" if _owner else None
    await channel.send(content=_ping, embed=embed, view=TestInteractiveDeliveryView(match, channel_id, is_spin, bowler))


async def _test_ia_show_shot(channel, match: TestMatchObj, channel_id: int, delivery: str):
    """Show shot-selection buttons, or auto-execute if AI is batting."""
    innings = match.current_innings
    striker = innings.batting_team["players"][innings.current_striker_idx]

    # AI auto-picks shot and executes
    if _test_ai_batting(match):
        _ai_shots = ["Drive", "Cut", "Pull", "Flick", "Loft", "Sweep", "Scoop", "Block", "Leave"]
        match.current_shot_selection = random.choice(_ai_shots)
        inn_idx = match.current_innings_idx
        desc, over_ended, innings_ended, session_ended = await asyncio.to_thread(_test_sim_one_ball, match)
        await _test_ia_ball_result(channel, match, channel_id, desc, over_ended, innings_ended, session_ended, inn_idx)
        return

    embed = discord.Embed(
        title=f"🏏 {striker['name']} faces {delivery}",
        description=f"Score: **{innings.total_runs}/{innings.wickets}** ({innings.overs_str} ov)",
        color=0x27ae60,
    )
    _owner = _test_batting_owner(match)
    _ping = f"<@{_owner}> ⚔️ (**{striker['name']}**) — a **{delivery}** is coming, pick your shot:" if _owner else None
    await channel.send(content=_ping, embed=embed, view=TestInteractiveShotView(match, channel_id))


async def _test_ia_ball_result(channel, match: TestMatchObj, channel_id: int,
                                desc: str, over_ended: bool, innings_ended: bool,
                                session_ended: bool, inn_idx: int):
    """Post ball result and advance to next delivery/over/innings as needed."""
    innings = match.innings_list[inn_idx]

    if "WICKET" in desc:
        color = 0xe74c3c
    elif "FOUR" in desc:
        color = 0xf39c12
    elif "SIX" in desc:
        color = 0x9b59b6
    elif "Dot" in desc:
        color = 0x7f8c8d
    else:
        color = 0x2ecc71

    embed = discord.Embed(description=desc, color=color)
    embed.add_field(
        name="Score",
        value=f"**{innings.total_runs}/{innings.wickets}** ({innings.overs_str} ov)",
        inline=True,
    )
    if not innings_ended:
        striker = innings.batting_team["players"][innings.current_striker_idx]
        embed.add_field(name="On Strike", value=striker["name"], inline=True)

    footer_parts = []
    if over_ended:
        footer_parts.append(f"Over complete")
    if session_ended:
        footer_parts.append("Session over!")
    if footer_parts:
        embed.set_footer(text=" · ".join(footer_parts))

    if session_ended:
        time_up = match.advance_session()
        if time_up:
            match.result = match.result or "Match Drawn"
            embed.set_footer(text="Day 5 complete — Match Drawn")

    _test_post_innings_logic(match)

    await channel.send(embed=embed)

    if match.result or match.day > 5:
        return await _test_finish_match(match, channel_id, channel)

    if innings_ended:
        # Show innings card then start fresh over
        await channel.send(embed=_render_test_innings_embed(match, inn_idx))
        return await _test_ia_start_over(channel, match, channel_id)

    if over_ended:
        # Show live scoreboard then pick next bowler
        await channel.send(embed=render_test_embed(match))
        return await _test_ia_start_over(channel, match, channel_id)

    # Same over continues - show next delivery prompt
    await _test_ia_show_delivery(channel, match, channel_id)


def _test_bowling_owner(match: TestMatchObj):
    """User ID that owns the team CURRENTLY BOWLING (None = AI). Keyed by team
    identity, so it's correct no matter who won the toss / bats first."""
    bt = match.current_innings.bowling_team
    if bt is getattr(match, "host_team", None):
        return getattr(match, "host_id", None)
    if bt is getattr(match, "p2_team", None):
        return getattr(match, "p2_id", None)
    return None

def _test_batting_owner(match: TestMatchObj):
    """User ID that owns the team CURRENTLY BATTING (None = AI)."""
    bt = match.current_innings.batting_team
    if bt is getattr(match, "host_team", None):
        return getattr(match, "host_id", None)
    if bt is getattr(match, "p2_team", None):
        return getattr(match, "p2_id", None)
    return None

def _test_ai_bowling(match: TestMatchObj) -> bool:
    """True when the AI (no p2) controls the team currently bowling."""
    return getattr(match, "p2_id", None) is None and \
        match.current_innings.bowling_team is getattr(match, "p2_team", match.team2)

def _test_ai_batting(match: TestMatchObj) -> bool:
    """True when the AI (no p2) controls the team currently batting."""
    return getattr(match, "p2_id", None) is None and \
        match.current_innings.batting_team is getattr(match, "p2_team", match.team2)


class TestInteractiveBowlerSelectView(discord.ui.View):
    def __init__(self, match: TestMatchObj, channel_id: int, options: list):
        super().__init__(timeout=300)
        self.match      = match
        self.channel_id = channel_id

        sel = discord.ui.Select(placeholder="Pick bowler...", options=options)
        sel.callback = self._on_select
        self.add_item(sel)

        exit_btn = discord.ui.Button(label="⏩ Exit to Menu", style=discord.ButtonStyle.secondary, row=1)
        exit_btn.callback = self._exit
        self.add_item(exit_btn)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        owner = _test_bowling_owner(self.match)
        if owner and interaction.user.id != owner:
            await interaction.response.send_message("❌ Only the bowling captain can select the bowler.", ephemeral=True)
            return False
        return True

    async def _on_select(self, interaction: discord.Interaction):
        await interaction.response.defer()
        await interaction.message.edit(view=None)
        bowler_name = interaction.data["values"][0]
        _test_prepare_over(self.match, bowler_name)
        self.match.current_innings.over_log = []   # fresh over
        await _test_ia_show_delivery(interaction.channel, self.match, self.channel_id)

    async def _exit(self, interaction: discord.Interaction):
        await interaction.response.defer()
        await interaction.message.edit(view=None)
        await interaction.channel.send(
            embed=render_test_embed(self.match),
            view=TestSimView(self.match, self.channel_id)
        )


class TestInteractiveDeliveryView(discord.ui.View):
    _PACE_VARIATIONS = ["Inswing", "Outswing", "Seam", "Fast", "Slow"]
    _PACE_LENGTHS    = ["Bouncer", "Full", "Good length", "Yorker", "Short"]
    _CUTTERS         = ["Off Cutter", "Leg Cutter", "Knuckle"]
    _OFF_SPIN = [
        ("Off spin",  discord.ButtonStyle.primary,   0),
        ("Arm ball",  discord.ButtonStyle.primary,   0),
        ("Doosra",    discord.ButtonStyle.danger,    0),
        ("Carrom",    discord.ButtonStyle.secondary, 0),
        ("Top spin",  discord.ButtonStyle.secondary, 1),
        ("Mystery",   discord.ButtonStyle.danger,    1),
    ]
    _LEG_SPIN = [
        ("Leg spin",  discord.ButtonStyle.primary,   0),
        ("Googly",    discord.ButtonStyle.danger,    0),
        ("Flipper",   discord.ButtonStyle.primary,   0),
        ("Slider",    discord.ButtonStyle.secondary, 0),
        ("Drifter",   discord.ButtonStyle.secondary, 1),
        ("Mystery",   discord.ButtonStyle.danger,    1),
    ]

    def __init__(self, match: TestMatchObj, channel_id: int, is_spin: bool, bowler: dict):
        super().__init__(timeout=120)
        self.match      = match
        self.channel_id = channel_id
        self._temp_var  = None
        self._is_spin   = is_spin

        mystery_used = getattr(match.current_innings, "mystery_bowled_this_over", False)

        if is_spin:
            opts = self._OFF_SPIN if "Off" in bowler["role"] else self._LEG_SPIN
            for label, style, row in opts:
                disabled = (label == "Mystery" and mystery_used)
                btn = discord.ui.Button(label=label, style=style, row=row, disabled=disabled)
                btn.callback = self._make_direct_cb(label)
                self.add_item(btn)
        else:
            # Row 0: Variation (same as T20/ODI PaceBowlingView)
            for var in self._PACE_VARIATIONS:
                btn = discord.ui.Button(label=var, style=discord.ButtonStyle.primary, row=0)
                btn.callback = self._make_var_cb(var)
                self.add_item(btn)
            # Row 1: Length (disabled until variation selected)
            for length in self._PACE_LENGTHS:
                btn = discord.ui.Button(label=length, style=discord.ButtonStyle.danger, row=1, disabled=True)
                btn.callback = self._make_len_cb(length)
                self.add_item(btn)
            # Row 2: Cutters (direct, no variation needed)
            for cutter in self._CUTTERS:
                btn = discord.ui.Button(label=cutter, style=discord.ButtonStyle.secondary, row=2)
                btn.callback = self._make_direct_cb(cutter)
                self.add_item(btn)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        owner = _test_bowling_owner(self.match)
        if owner and interaction.user.id != owner:
            await interaction.response.send_message("❌ Only the bowling captain selects the delivery.", ephemeral=True)
            return False
        return True

    def _make_var_cb(self, var: str):
        async def cb(interaction: discord.Interaction):
            self._temp_var = var
            for item in self.children:
                if item.row == 0:
                    item.disabled = True
                elif item.row == 1:
                    item.disabled = False
            await interaction.response.edit_message(view=self)
        return cb

    def _make_len_cb(self, length: str):
        async def cb(interaction: discord.Interaction):
            await interaction.response.defer()
            await interaction.message.edit(view=None)
            delivery = f"{self._temp_var} {length}"
            self.match.current_delivery_selection = delivery
            await _test_ia_show_shot(interaction.channel, self.match, self.channel_id, delivery)
        return cb

    def _make_direct_cb(self, delivery: str):
        async def cb(interaction: discord.Interaction):
            await interaction.response.defer()
            await interaction.message.edit(view=None)
            if delivery == "Mystery":
                self.match.current_innings.mystery_bowled_this_over = True
            self.match.current_delivery_selection = delivery
            await _test_ia_show_shot(interaction.channel, self.match, self.channel_id, delivery)
        return cb


class TestInteractiveShotView(discord.ui.View):
    _SHOTS = [
        ("Drive",  discord.ButtonStyle.primary,   0),
        ("Cut",    discord.ButtonStyle.primary,   0),
        ("Pull",   discord.ButtonStyle.success,   0),
        ("Flick",  discord.ButtonStyle.success,   0),
        ("Loft",   discord.ButtonStyle.danger,    1),
        ("Sweep",  discord.ButtonStyle.danger,    1),
        ("Scoop",  discord.ButtonStyle.danger,    1),
        ("Block",  discord.ButtonStyle.secondary, 1),
        ("Leave",  discord.ButtonStyle.secondary, 1),
    ]

    def __init__(self, match: TestMatchObj, channel_id: int):
        super().__init__(timeout=120)
        self.match      = match
        self.channel_id = channel_id

        for label, style, row in self._SHOTS:
            btn = discord.ui.Button(label=label, style=style, row=row)
            btn.callback = self._make_cb(label)
            self.add_item(btn)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        owner = _test_batting_owner(self.match)
        if owner and interaction.user.id != owner:
            await interaction.response.send_message("❌ Only the batting captain selects the shot.", ephemeral=True)
            return False
        return True

    def _make_cb(self, shot: str):
        async def cb(interaction: discord.Interaction):
            await interaction.response.defer()
            await interaction.message.edit(view=None)
            self.match.current_shot_selection = shot
            inn_idx = self.match.current_innings_idx
            desc, over_ended, innings_ended, session_ended = await asyncio.to_thread(
                _test_sim_one_ball, self.match
            )
            await _test_ia_ball_result(
                interaction.channel, self.match, self.channel_id,
                desc, over_ended, innings_ended, session_ended, inn_idx
            )
        return cb


class TestSimView(discord.ui.View):
    def __init__(self, match: TestMatchObj, channel_id: int):
        super().__init__(timeout=600)
        self.match      = match
        self.channel_id = channel_id

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        host = getattr(self.match, "host_id", None)
        p2   = getattr(self.match, "p2_id",   None)
        uid  = interaction.user.id
        if host and uid != host and uid != p2:
            await interaction.response.send_message("❌ Only match participants can interact with this.", ephemeral=True)
            return False
        return True

    async def _check_host(self, interaction: discord.Interaction) -> bool:
        """Simulation buttons are host-only; batting declare is handled separately."""
        if interaction.user.id != getattr(self.match, "host_id", interaction.user.id):
            await interaction.response.send_message("❌ Only the match host can control simulation.", ephemeral=True)
            return False
        return True

    # Row 0: Interactive / quick simulation

    @discord.ui.button(label="🏏 Play Interactive", style=discord.ButtonStyle.success, row=0)
    async def play_interactive(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await self._check_host(interaction): return
        await interaction.response.defer()
        await interaction.message.edit(view=None)
        await _test_ia_start_over(interaction.channel, self.match, self.channel_id)

    @discord.ui.button(label="1 Over", style=discord.ButtonStyle.primary, row=0)
    async def sim_one_over(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await self._check_host(interaction): return
        await interaction.response.defer()
        await interaction.message.edit(view=None)
        match   = self.match
        inn_idx = match.current_innings_idx

        verbose_text, _ = await asyncio.to_thread(_test_sim_one_over_verbose, match)

        if match.overs_in_session >= 30:
            match.advance_session()

        sim_inn       = match.innings_list[inn_idx]
        innings_ended = sim_inn.is_complete

        _test_post_innings_logic(match)

        if verbose_text:
            await interaction.channel.send(embed=discord.Embed(description=verbose_text, color=0x2c3e50))

        if match.result or match.day > 5:
            if innings_ended:
                await interaction.channel.send(embed=_render_test_innings_embed(match, inn_idx))
            return await _test_finish_match(match, self.channel_id, interaction.channel)

        if innings_ended:
            await interaction.channel.send(embed=_render_test_innings_embed(match, inn_idx))
        await interaction.channel.send(embed=render_test_embed(match), view=TestSimView(match, self.channel_id))

    @discord.ui.button(label="🎲 1 Ball", style=discord.ButtonStyle.secondary, row=0)
    async def sim_one_ball(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await self._check_host(interaction): return
        await interaction.response.defer()
        await interaction.message.edit(view=None)
        match   = self.match
        inn_idx = match.current_innings_idx

        desc, over_ended, innings_ended, session_ended = await asyncio.to_thread(_test_sim_one_ball, match)

        if "WICKET" in desc:    color = 0xe74c3c
        elif "FOUR" in desc:    color = 0xf39c12
        elif "SIX" in desc:     color = 0x9b59b6
        elif "Dot" in desc:     color = 0x7f8c8d
        else:                   color = 0x2ecc71

        inn    = match.innings_list[inn_idx]
        embed  = discord.Embed(description=desc, color=color)
        embed.add_field(name="Score", value=f"**{inn.total_runs}/{inn.wickets}** ({inn.overs_str} ov)", inline=True)
        if not innings_ended:
            striker = inn.batting_team["players"][inn.current_striker_idx]
            embed.add_field(name="On Strike", value=striker["name"], inline=True)
        if session_ended:
            time_up = match.advance_session()
            if time_up:
                match.result = match.result or "Match Drawn"
                embed.set_footer(text="Day 5 complete — Match Drawn")
            else:
                embed.set_footer(text="Session complete")
        elif over_ended:
            embed.set_footer(text="Over complete")
            inn.over_log = []   # reset timeline for the next over

        _test_post_innings_logic(match)
        await interaction.channel.send(embed=embed)

        if match.result or match.day > 5:
            if innings_ended:
                await interaction.channel.send(embed=_render_test_innings_embed(match, inn_idx))
            return await _test_finish_match(match, self.channel_id, interaction.channel)

        if innings_ended:
            await interaction.channel.send(embed=_render_test_innings_embed(match, inn_idx))

        await interaction.channel.send(embed=render_test_embed(match), view=TestSimView(match, self.channel_id))

    @discord.ui.button(label="⚡ Multiple Overs", style=discord.ButtonStyle.primary, row=0)
    async def sim_multiple_overs(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await self._check_host(interaction): return
        await interaction.response.send_modal(
            TestMultipleOversModal(self.match, self.channel_id, interaction.channel)
        )

    # Row 1: Session / Day / Innings

    @discord.ui.button(label="☕ Session", style=discord.ButtonStyle.secondary, row=1)
    async def sim_session(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await self._check_host(interaction): return
        await interaction.response.defer()
        await interaction.message.edit(view=None)
        match   = self.match
        snap    = _test_take_snapshot(match)
        inn_idx = match.current_innings_idx

        await asyncio.to_thread(_test_sim_session, match)

        # Detect mid-session innings end.
        # After FULL session: advance_session() resets overs_in_session -> 0.
        # After MID-SESSION stop: overs_in_session left at partial count (> 0).
        sim_inn         = match.innings_list[inn_idx]
        innings_ended   = sim_inn.is_complete and match.overs_in_session > 0
        remaining_overs = 30 - match.overs_in_session if innings_ended else 0

        _test_post_innings_logic(match)

        sess_embed = _render_test_session_embed(match, snap)
        if innings_ended and remaining_overs > 0:
            sess_embed.set_footer(
                text=f"⚠️  Innings ended mid-session — {remaining_overs} over{'s' if remaining_overs != 1 else ''} still remain. Next 'Session' will continue this session."
            )

        if match.result or match.day > 5:
            await interaction.channel.send(embed=sess_embed)
            if innings_ended:
                await interaction.channel.send(embed=_render_test_innings_embed(match, inn_idx))
            return await _test_finish_match(match, self.channel_id, interaction.channel)

        await interaction.channel.send(embed=sess_embed)
        if innings_ended:
            await interaction.channel.send(embed=_render_test_innings_embed(match, inn_idx))
        await interaction.channel.send(embed=render_test_embed(match), view=TestSimView(match, self.channel_id))

    @discord.ui.button(label="📅 Full Day", style=discord.ButtonStyle.secondary, row=1)
    async def sim_full_day(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await self._check_host(interaction): return
        await interaction.response.defer()
        await interaction.message.edit(view=None)
        match     = self.match
        start_day = match.day
        iters     = 0

        while match.day == start_day and not match.result and match.day <= 5 and iters < 8:
            iters  += 1
            inn_idx = match.current_innings_idx
            snap    = _test_take_snapshot(match)

            await asyncio.to_thread(_test_sim_session, match)

            sim_inn         = match.innings_list[inn_idx]
            innings_ended   = sim_inn.is_complete and match.overs_in_session > 0
            remaining_overs = 30 - match.overs_in_session if innings_ended else 0

            _test_post_innings_logic(match)

            sess_embed = _render_test_session_embed(match, snap)
            if innings_ended and remaining_overs > 0:
                sess_embed.set_footer(
                    text=f"⚠️  Innings ended mid-session — {remaining_overs} over{'s' if remaining_overs != 1 else ''} still remain."
                )

            await interaction.channel.send(embed=sess_embed)
            if innings_ended:
                await interaction.channel.send(embed=_render_test_innings_embed(match, inn_idx))

            if match.result or match.day > 5:
                return await _test_finish_match(match, self.channel_id, interaction.channel)

        await interaction.channel.send(embed=render_test_embed(match), view=TestSimView(match, self.channel_id))

    @discord.ui.button(label="🏟️ Innings", style=discord.ButtonStyle.danger, row=1)
    async def sim_innings(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await self._check_host(interaction): return
        await interaction.response.defer()
        await interaction.message.edit(view=None)
        match   = self.match
        inn_idx = match.current_innings_idx
        await asyncio.to_thread(_test_sim_innings, match)
        _test_post_innings_logic(match)
        inn_embed = _render_test_innings_embed(match, inn_idx)
        if match.result or match.day > 5:
            await interaction.channel.send(embed=inn_embed)
            return await _test_finish_match(match, self.channel_id, interaction.channel)
        await interaction.channel.send(embed=inn_embed)
        await interaction.channel.send(embed=render_test_embed(match), view=TestSimView(match, self.channel_id))

    # Row 2: Declaration

    @discord.ui.button(label="📣 Declare", style=discord.ButtonStyle.danger, row=2)
    async def declare_innings(self, interaction: discord.Interaction, button: discord.ui.Button):
        match = self.match
        inn   = match.current_innings
        if inn.is_complete:
            await interaction.response.send_message("❌ The current innings is already over.", ephemeral=True)
            return
        # AI team cannot declare via button (simulation handles AI declarations automatically)
        if _test_ai_batting(match):
            await interaction.response.send_message("❌ The AI team manages its own innings.", ephemeral=True)
            return
        # Only the batting captain may declare
        batting_owner = match.host_id if inn.batting_team is match.team1 else getattr(match, "p2_id", match.host_id)
        if interaction.user.id != batting_owner:
            await interaction.response.send_message("❌ Only the batting captain can declare.", ephemeral=True)
            return
        score = f"{inn.total_runs}/{inn.wickets} ({inn.overs_str} ov)"
        await interaction.response.send_message(
            f"📣 **Declare at {score}?** This will close the innings immediately.",
            view=TestDeclareConfirmView(match, self.channel_id, interaction.message),
            ephemeral=True
        )


class TestDeclareConfirmView(discord.ui.View):
    def __init__(self, match: TestMatchObj, channel_id: int, sim_message):
        super().__init__(timeout=60)
        self.match       = match
        self.channel_id  = channel_id
        self.sim_message = sim_message

    @discord.ui.button(label="✅ Yes, Declare", style=discord.ButtonStyle.danger)
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button):
        match = self.match
        inn   = match.current_innings
        inn_idx = match.current_innings_idx

        inn.declared    = True
        inn.is_complete = True

        _test_post_innings_logic(match)

        score = f"{inn.total_runs}/{inn.wickets}d ({inn.overs_str} ov)"
        await interaction.response.send_message(
            f"📣 **{inn.batting_team['name']} have declared at {score}!**"
        )

        try:
            await self.sim_message.edit(view=None)
        except Exception:
            pass

        if match.result or match.day > 5:
            await interaction.channel.send(embed=_render_test_innings_embed(match, inn_idx))
            return await _test_finish_match(match, self.channel_id, interaction.channel)

        await interaction.channel.send(embed=_render_test_innings_embed(match, inn_idx))
        await interaction.channel.send(embed=render_test_embed(match), view=TestSimView(match, self.channel_id))

    @discord.ui.button(label="❌ Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_message("Declaration cancelled.", ephemeral=True)
        self.stop()


async def _begin_test_match(channel, state):
    """Branch from start_match for Test (format_overs == 90) matches."""
    _sid = getattr(state, "tournament_server_id", None) or (str(channel.guild.id) if getattr(channel, "guild", None) else None)
    t1 = {"name": state.t1_name, "players": with_captain(apply_server_overrides(state.t1_roster, _sid)), "color": getattr(state, 't1_color', '#1D4ED8')}
    t2 = {"name": state.t2_name, "players": with_captain(apply_server_overrides(state.t2_roster, _sid)), "color": getattr(state, 't2_color', '#DC2626')}
    weather = state.weather

    def _carry_tournament(m):
        """Copy the tournament identity off the setup state onto the Test match.
        Without this a Test launched from `cvt play` finishes as an anonymous match and
        the fixture is never marked completed - _test_finish_match dispatches the
        completion event off exactly these attributes."""
        m.tournament_server_id = getattr(state, "tournament_server_id", None)
        m.tournament_match_id = getattr(state, "tournament_match_id", None)
        m.manager_id = getattr(state, "manager_id", None)
        m.tournament_name = getattr(state, "tournament_name", "TOURNAMENT")
        m.tournament_type = getattr(state, "tournament_type", None)
        return m

    # sim_only (/simulatematch): fully auto
    if getattr(state, 'sim_only', False):
        winner_team = random.choice([t1, t2])
        loser_team  = t2 if winner_team is t1 else t1
        decision    = random.choice(["Bat", "Bowl"])
        t_bat  = winner_team if decision == "Bat" else loser_team
        t_bowl = loser_team  if decision == "Bat" else winner_team
        await channel.send(
            f"🪙 **Toss!** **{winner_team['name']}** wins and elects to **{decision}** first!\n"
            f"*Simulating 5-day Test... ⚙️*")
        match = _carry_tournament(TestMatchObj(t_bat, t_bowl, state.pitch, weather, pink_ball=getattr(state, "pink_ball", False)))
        match.is_player_test = getattr(state, "is_player_test", False)
        active_test_matches[channel.id] = match
        await asyncio.to_thread(_test_sim_match, match)
        await _test_finish_match(match, channel.id, channel)
        return

    # The toss already ran before the XIs - just apply the stored result.
    # winner None = the AI side (team 2).
    winner_is_p1 = (state.toss_winner_id == state.p1_id)
    winning_team = t1 if winner_is_p1 else t2
    losing_team  = t2 if winner_is_p1 else t1
    t_bat  = winning_team if state.toss_choice == "Bat" else losing_team
    t_bowl = losing_team  if state.toss_choice == "Bat" else winning_team

    match          = _carry_tournament(TestMatchObj(t_bat, t_bowl, state.pitch, weather, pink_ball=getattr(state, "pink_ball", False)))
    match.is_player_test = getattr(state, "is_player_test", False)
    match.host_id  = state.p1_id
    match.p2_id    = getattr(state, "p2_id", None)
    match.host_team = t1            # team identity -> owner (NOT bat/bowl order)
    match.p2_team   = t2
    active_test_matches[channel.id] = match
    await channel.send(f"**{t_bat['name']}** will bat first.\n\nChoose how to simulate:")
    await channel.send(embed=render_test_embed(match), view=TestSimView(match, channel.id))


@bot.tree.command(name="simulatematch", description="Simulate a full match between two custom teams instantly.")
async def simulatematch_cmd(interaction: discord.Interaction):
    
    await interaction.response.defer()
    if is_channel_restricted(str(interaction.channel.id)):
        return await interaction.edit_original_response(content="❌ Matches are **disabled** in this channel. Please switch to a dedicated bot channel to play!")

    allowed, reason = await asyncio.to_thread(check_potential_quota, str(interaction.user.id), str(interaction.guild.id) if interaction.guild else None, str(ADMIN_DISCORD_ID))
    if not allowed: return await interaction.edit_original_response(content=reason)

    if interaction.channel.id in active_games: 
        
        return await interaction.edit_original_response(content="❌ A match is already in progress in this channel. Use `/endmatch` to stop it.")
    if interaction.channel.id in active_setups: 
        
        return await interaction.edit_original_response(content="❌ A setup is already happening here. Use `/endmatch` to cancel it.")

    state = MatchSetupState(interaction.user, None, interaction.user.id, None)
    state.sim_only = True
    
    active_setups[interaction.channel.id] = ("format_selection", state)
    setup_states[interaction.channel.id] = state

    await interaction.edit_original_response(content=f"⚙️ **Custom Simulation Setup**\n**Host:** {interaction.user.mention}\n\nYou will be prompted to provide the Playing XI for *both* teams.\nStep 1: Select Format below:", view=FormatSelectView(state, interaction.channel))

@bot.event
async def on_start_tournament_match(channel, manager_id, tourney, match_data):
    # Every launch path (cvt play / play_next / next_match / challenge, prefix + slash)
    # funnels through this event, so one check here is the backstop that stops a second
    # tournament match from taking over a channel that is already playing one. The
    # commands themselves also check up-front, so this rarely fires - but it must run
    # BEFORE any tournament state is touched below.
    busy = _channel_busy_msg(channel.id)
    if busy:
        return await channel.send(busy)

    team1_name = match_data["team1"]
    team2_name = match_data["team2"]
    # Reload fresh tourney so injury data from the last match is current
    tourney = get_server_tournament(str(tourney["server_id"])) or tourney
    t1_data = next(t for t in tourney["teams"] if t["name"] == team1_name)
    t2_data = next(t for t in tourney["teams"] if t["name"] == team2_name)

    current_mid = match_data["match_id"]

    # Injury expiry is COUNT-based and counted down at match COMPLETION
    # (see on_tournament_match_complete) - NOT here. That way, starting a match that is
    # then abandoned/incomplete does not consume an injury. At match start we only need to
    # leave still-injured players out of the XI, which available_squad() does below.

    # Injuries are now reported immediately when a match completes
    # (see on_tournament_match_complete), so nothing to announce here.
    tourney.pop("pending_injury_news", None)

    save_tournament(tourney)

    # Filter injured players from XI selection (fallback to full squad if < 11 fit)
    def available_squad(squad):
        fit = [p for p in squad if not p.get("injured")]
        return fit if len(fit) >= 11 else squad

    p1_id = int(t1_data["owner_id"])
    p2_id = int(t2_data["owner_id"])

    state = MatchSetupState(None, None, p1_id, p2_id)
    state.t1_name = team1_name
    state.t2_name = team2_name
    state.t1_squad = available_squad(t1_data["squad"])
    state.t2_squad = available_squad(t2_data["squad"])
    state.t1_color = t1_data.get("color", "#6B7280")
    state.t2_color = t2_data.get("color", "#6B7280")
    state.tournament_server_id = tourney["server_id"]
    state.tournament_match_id = match_data["match_id"]
    # Only a designated tournament manager may drive BOTH teams. If the launcher is
    # merely a participating owner (or a server admin who isn't a listed manager), they
    # get no cross-team control - otherwise they could set the opponent's XI, call the
    # toss and pick the opponent's bowler by launching their own match.
    state.manager_id = manager_id if str(manager_id) in tourney.get("managers", []) else None
    state.tournament_name = tourney["name"]
    state.tournament_type = tourney.get("tournament_type", "round_robin")

    # Default XIs (resolved against the FIT squad - an injured/missing player
    # invalidates the default and the owner types the XI instead).
    state.t1_default_xi = resolve_default_xi(t1_data, state.t1_squad)
    state.t2_default_xi = resolve_default_xi(t2_data, state.t2_squad)
    state.t1_default_captain = t1_data.get("default_captain")
    state.t2_default_captain = t2_data.get("default_captain")
    # Default impact subs (impact tournaments): auto-applied with the default XI.
    state.t1_default_subs = resolve_default_subs(t1_data, state.t1_squad, state.t1_default_xi or [])
    state.t2_default_subs = resolve_default_subs(t2_data, state.t2_squad, state.t2_default_xi or [])
    state.format_overs = tourney.get("format_overs", 20)
    state.impact_player = tourney.get("impact_player", False)

    # Auto/home conditions mode: preset pitch+weather so this match skips the picker.
    if tourney.get("conditions_mode", "manual") != "manual":
        md = next((m for m in tourney.get("schedule", []) if m["match_id"] == match_data["match_id"]), match_data)
        if not (md.get("pitch") and md.get("weather")):
            assign_tournament_conditions(tourney)
            save_tournament(tourney)
            md = next((m for m in tourney.get("schedule", []) if m["match_id"] == match_data["match_id"]), md)
        if md.get("pitch") and md.get("weather"):
            state.pitch = md["pitch"]
            state.weather = md["weather"]
            state.conditions_preset = True

    active_setups[channel.id] = ("tournament_setup", state)

    if tourney.get("tournament_type") == "t20_world_cup":
        r_label = match_data.get("round", f"Match {match_data['match_id']}")
        try:
            banner_buf = await run_render(generate_t20wc_match_banner, tourney, match_data)
            await channel.send(
                f"🏆 **{tourney['name']}** — **{r_label}**\n<@{p1_id}> vs <@{p2_id}>",
                file=discord.File(banner_buf, filename="match_banner.png")
            )
        except Exception as e:
            print(f"Match banner failed: {e}")
            await channel.send(f"🏆 **Tournament Match {match_data['match_id']}**\n**{team1_name}** (<@{p1_id}>) vs **{team2_name}** (<@{p2_id}>)\n\nFormat: **{state.format_overs} Overs**")
    else:
        await channel.send(f"🏆 **Tournament Match {match_data['match_id']}**\n**{team1_name}** (<@{p1_id}>) vs **{team2_name}** (<@{p2_id}>)\n\nFormat: **{state.format_overs} Overs**")

    # Conditions + toss first, so both owners pick their XI knowing the result.
    await proceed_to_conditions(channel, state)

def _force_end_channel(channel_id) -> bool:
    """Tear down EVERY kind of activity in a channel (match / setup / test / draft).
    Returns True if anything was actually cleared. Shared by slash + prefix endmatch."""
    cleared = False
    if channel_id in active_games:
        del active_games[channel_id]; cleared = True
    _end_career_broadcast(channel_id)
    if channel_id in active_setups:
        del active_setups[channel_id]; cleared = True
    if channel_id in active_test_matches:
        del active_test_matches[channel_id]; cleared = True
    # Pre-match setup (format->pitch select): flag it cancelled so the live setup views bail.
    st = setup_states.pop(channel_id, None)
    if st is not None:
        st.cancelled = True; cleared = True
    # Running draft: cancel its asyncio task so the wait_for loop aborts immediately.
    if channel_id in active_drafts:
        active_drafts.discard(channel_id); cleared = True
    task = draft_tasks.pop(channel_id, None)
    if task is not None and not task.done():
        task.cancel(); cleared = True
    draft_players.pop(channel_id, None)
    channel_activity.pop(channel_id, None)
    channel_started.pop(channel_id, None)
    return cleared


@bot.tree.command(name="endmatch", description="Force cancel the current match or setup in this channel.")
async def endmatch_cmd(interaction: discord.Interaction):
    channel_id = interaction.channel.id
    if not _channel_has_activity(channel_id):
        return await interaction.response.send_message("⚠️ There is no active match or setup running in this channel.", ephemeral=True)
    # Permission is resolved from the LIVE activity, so it has to be checked before the
    # teardown wipes the participants we'd check against.
    if not _may_control_channel(interaction.user, channel_id):
        return await interaction.response.send_message(CONTROL_DENIED, ephemeral=True)
    cleared = _force_end_channel(channel_id)
    if cleared:
        await interaction.response.send_message("🛑 **Match and setup forcefully terminated.** Memory cleared.")
    else:
        await interaction.response.send_message("⚠️ There is no active match or setup running in this channel.", ephemeral=True)


def _bind_later_names():
    """Called by cricverse/__init__.py once every module has loaded: these
    names are defined in modules later in the load order."""
    global resolve_default_subs, resolve_default_xi
    from cricverse.players import resolve_default_subs, resolve_default_xi
