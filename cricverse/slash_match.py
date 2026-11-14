"""/match and Test match rendering."""
import discord
import random
import asyncio
import io
from engine.test_simulation import (
    TestMatch as TestMatchObj, simulate_n_overs_verbose as _test_sim_n_overs_verbose,
    _check_result as _test_check_result, _start_next_innings as _test_start_next_innings,
    _player_of_match as _test_player_of_match,
)
from engine.test_image import (
    generate_test_summary_image as _ti_summary, generate_test_scorecard_image as _ti_scorecard,
)
from core.subscription_manager import (
    check_potential_quota, is_channel_restricted, get_match_log_channel,
)
from core import global_stats as gstats
from core import conditions_stats as cstats
from core.owners import ADMIN_DISCORD_ID
from cricverse.state import (
    _format_match_no_label, _increment_match_count, active_games, active_setups,
    active_test_matches, bot, setup_states,
)
from cricverse.views.setup import FormatSelectView, MatchSetupState
from core.render_pool import run_render


# The Slash Command Initialization

@bot.tree.command(name="match", description="Start a new Cricket Match simulation.")
async def match_cmd(interaction: discord.Interaction, opponent: discord.Member = None):
    
    # Instantly defer to prevent 10062 timeouts while Cloud DB wakes up
    await interaction.response.defer()
    
    if is_channel_restricted(str(interaction.channel.id)):
        return await interaction.edit_original_response(content="❌ Matches are **disabled** in this channel. Please switch to a dedicated bot channel to play!")
        
    # Run DB check in background thread so bot heartbeat doesn't block
    allowed, reason = await asyncio.to_thread(check_potential_quota, str(interaction.user.id), str(interaction.guild.id) if interaction.guild else None, str(ADMIN_DISCORD_ID))
    if not allowed: return await interaction.edit_original_response(content=reason)

    if interaction.channel.id in active_games: 
        
        return await interaction.edit_original_response(content="❌ A match is already in progress in this channel. Use `/endmatch` to stop it.")
    if interaction.channel.id in active_setups: 
        
        return await interaction.edit_original_response(content="❌ A setup is already happening here. Use `/endmatch` to cancel it.")
    if opponent and opponent.bot: 
    
        return await interaction.edit_original_response(content="❌ Cannot challenge a bot user.")

    state = MatchSetupState(interaction.user, opponent, interaction.user.id, opponent.id if opponent else None)
    
    # FIX: Register the setup immediately so /endmatch works instantly!
    active_setups[interaction.channel.id] = ("format_selection", state)
    setup_states[interaction.channel.id] = state
    
    opp_str = opponent.mention if opponent else "🤖 AI"
    
    await interaction.edit_original_response(content=f"🏏 **Match Setup**\n**Host:** {interaction.user.mention}\n**Opponent:** {opp_str}\n\nStep 1: Select Format below:", view=FormatSelectView(state, interaction.channel))

# ---- Test match simulation ----

_TEST_SESSION_NAMES = {1: "Morning", 2: "Afternoon", 3: "Evening"}
_TEST_SESSION_NAMES_PINK = {1: "Afternoon", 2: "Twilight", 3: "Night"}   # day-night Test

def _test_session_name(match, session=None):
    s = match.session if session is None else session
    names = _TEST_SESSION_NAMES_PINK if getattr(match, "pink_ball", False) else _TEST_SESSION_NAMES
    return names.get(s, "Morning")

# Rain weather types aren't in the test engine - map them to closest equivalent


def render_test_embed(match: TestMatchObj) -> discord.Embed:
    """Live scoreboard - ODI/T20 style with per-team rows showing all innings."""
    innings = match.current_innings
    embed   = discord.Embed(color=0xFFFFFF)

    sess  = _test_session_name(match)
    if getattr(match, "pink_ball", False):
        sess = f"<:pink:1518481735266996255> {sess}"
    inns  = match.innings_list

    overs_done_today = (match.session - 1) * 30 + match.overs_in_session
    overs_left_today = max(0, 90 - overs_done_today)

    desc  = f"**<a:ball:1510370830163640320> LIVE SCOREBOARD**\n"
    desc += f"-# Day {match.day} · {sess} Session  ·  {match.pitch} / {match.weather}  ·  {overs_left_today} ov left today"
    if match.follow_on_enforced:
        desc += "  ·  ⚠️ Follow-on"
    desc += "\n\n"

    # Helper: format one innings score
    def _sc(inn):
        dec = "(d)" if getattr(inn, "declared", False) else ""
        if inn is innings and not inn.is_complete:
            return f"{inn.total_runs}/{inn.wickets}  ({inn.overs_str})"
        return f"{inn.total_runs}/{inn.wickets}{dec}"

    # One row per team - both innings on the same line separated by " & "
    for team in [match.team1, match.team2]:
        tnm         = team["name"]
        is_batting  = (innings.batting_team["name"] == tnm)
        team_inns   = [i for i in inns if i.batting_team["name"] == tnm]

        if not team_inns:
            score_str = "Yet to Bat"
        else:
            score_str = " & ".join(_sc(i) for i in team_inns)

        ball   = "<a:live:1510367738684641463> " if is_batting else ""
        prefix = "### "
        desc  += f"{prefix}{ball}**{tnm}**  {score_str}\n"

    # Lead / Trail totals
    t1_tot = sum(i.total_runs for i in inns if i.batting_team["name"] == match.team1["name"])
    t2_tot = sum(i.total_runs for i in inns if i.batting_team["name"] == match.team2["name"])
    diff   = abs(t1_tot - t2_tot)
    if diff == 0:
        lead_str = "Scores level"
    else:
        leading  = match.team1["name"] if t1_tot > t2_tot else match.team2["name"]
        lead_str = f"{leading[:12]} lead by {diff}"

    # Current batters
    desc += f"\n**`{'BATTER':<16}{'R':<5}{'B':<5}{'SR':<6}`**\n"
    for idx in range(min(innings.next_batter_idx, len(innings.batting_team["players"]))):
        p  = innings.batting_team["players"][idx]
        st = innings.batting_stats[p["name"]]
        if st.dismissal == "not out":
            mk = "*" if idx == innings.current_striker_idx else " "
            sr = round(st.runs_scored / st.balls_faced * 100, 1) if st.balls_faced else 0.0
            desc += f"`{p['name'][:14]:<14}{mk:<2}{st.runs_scored:<5}{st.balls_faced:<5}{sr:<6.1f}`\n"

    desc += f"\n`P'Ship: {innings.partnership_runs}  {lead_str}`\n"

    # Current bowler row + over timeline (matches T20/ODI layout)
    desc += f"\n**`{'BOWLER':<17}{'O':<8}{'R':<5}{'W'}`**\n"
    cb = innings.current_bowler or innings.prev_bowler
    if cb:
        cbs = innings.bowling_stats[cb["name"]]
        desc += f"`{cb['name'][:16]:<17}{cbs.overs_str:<8}{cbs.runs_conceded:<5}{cbs.wickets_taken}`\n"
    tl = getattr(innings, "over_log", [])[-6:]
    timeline_str = " ".join(tl) if tl else "Starting over..."
    desc += f"**Timeline**\n{timeline_str}\n"

    # Innings-4 chase equation
    if match.current_innings_idx == 3:
        bat_nm     = innings.batting_team["name"]
        t_bat_prev = sum(i.total_runs for i in inns[:-1] if i.batting_team["name"] == bat_nm)
        t_field    = sum(i.total_runs for i in inns if i.batting_team["name"] != bat_nm)
        still_need = max(0, t_field - t_bat_prev - innings.total_runs + 1)
        if still_need > 0:
            desc += f"-# Equation: Need **{still_need}** more runs to win"
        else:
            desc += f"-# 🏆 Target reached!"

    embed.description = desc[:4096]
    return embed


def render_test_final_embed(match: TestMatchObj) -> discord.Embed:
    """Final match embed - compact per-innings summary (image has the full detail)."""
    embed = discord.Embed(title="📋 Test Match Scorecard", color=discord.Color.gold())
    result = match.result or "Match Drawn"
    embed.description = f"**Result:** {result}\n"

    for inn in match.innings_list:
        # Top 3 batters by runs
        top_bat = sorted(
            [(p, inn.batting_stats[p["name"]]) for p in inn.batting_team["players"]
             if inn.batting_stats[p["name"]].balls_faced > 0],
            key=lambda x: x[1].runs_scored, reverse=True
        )[:3]
        # Top 2 bowlers by wickets
        top_bowl = sorted(
            [(p, inn.bowling_stats[p["name"]]) for p in inn.bowling_team["players"]
             if inn.bowling_stats[p["name"]].balls_bowled > 0],
            key=lambda x: (x[1].wickets_taken, -x[1].runs_conceded), reverse=True
        )[:2]

        lines = [f"**Total: {inn.total_runs}/{inn.wickets}** ({inn.overs_str} ov)\n```"]
        for p, st in top_bat:
            not_out = "*" if st.dismissal == "not out" else ""
            lines.append(f"{p['name'][:18]:<20} {st.runs_scored}{not_out} ({st.balls_faced}b)")
        lines.append("---")
        for p, st in top_bowl:
            lines.append(f"{p['name'][:18]:<20} {st.wickets_taken}/{st.runs_conceded} ({st.overs_str})")
        lines.append("```")

        embed.add_field(
            name=f"Innings {inn.innings_num} — {inn.batting_team['name']}",
            value="\n".join(lines),
            inline=True
        )

    embed.set_footer(text=f"Pitch: {match.pitch}  ·  Weather: {match.weather}")
    return embed


def _test_post_innings_logic(match: TestMatchObj):
    """After a session/innings completes: check result, handle follow-on, start next innings if needed.
    Returns the follow-on message string (empty if none)."""
    follow_on_msg = ""
    if match.follow_on_msg:
        follow_on_msg = match.follow_on_msg
        match.follow_on_msg = ""

    curr = match.current_innings
    if curr.wickets >= 10:
        curr.is_complete = True

    res = _test_check_result(match)
    if res:
        match.result = res

    if not match.result and match.day <= 5 and curr.is_complete:
        if len(match.innings_list) < 4:
            _test_start_next_innings(match)
        else:
            match.result = match.result or "Match Drawn"

    if match.day > 5 and not match.result:
        match.result = "Match Drawn (time)"

    return follow_on_msg


def _test_take_snapshot(match: TestMatchObj) -> dict:
    """Capture match state before a simulation step so we can compute deltas afterwards."""
    return {
        "day": match.day,
        "session": match.session,
        "innings_count": len(match.innings_list),
        "innings": [
            {
                "runs":     inn.total_runs,
                "wkts":     inn.wickets,
                "balls":    inn.total_balls,
                "fow_len":  len(inn.fow),
                "complete": inn.is_complete,
                "inn_num":  inn.innings_num,
                "bat_name": inn.batting_team["name"],
                "bowl_stats": {
                    p["name"]: {
                        "balls": inn.bowling_stats[p["name"]].balls_bowled,
                        "runs":  inn.bowling_stats[p["name"]].runs_conceded,
                        "wkts":  inn.bowling_stats[p["name"]].wickets_taken,
                    }
                    for p in inn.bowling_team["players"]
                },
            }
            for inn in match.innings_list
        ],
    }


def _test_session_commentary(
    runs_added: int, wkts_fell: int, balls_used: int, rr: float,
    new_fow: list, sess_bowlers: list, match: TestMatchObj, inn
) -> str:
    lines = []

    # Session character
    if balls_used == 0:
        return ""
    if rr >= 4.5:
        lines.append(random.choice([
            "The batting side were in full flow, finding the boundary at will.",
            "A dominant session with the bat — the bowlers had no answers.",
            "Runs flowed freely as the batting side took complete control.",
        ]))
    elif rr >= 3.5:
        lines.append(random.choice([
            "A productive session with bat meeting ball cleanly throughout.",
            "Good strokeplay from the batting side kept the scoreboard ticking.",
            "The batters built on a solid base, rotating strike and punishing the bad ball.",
        ]))
    elif rr >= 2.5:
        lines.append(random.choice([
            "A hard-fought session with neither side gaining a decisive edge.",
            "Both bat and ball had their moments in a closely contested session.",
            "Controlled cricket from both sides — the contest remained tight.",
        ]))
    elif rr >= 1.5:
        lines.append(random.choice([
            "The bowlers were on top, making every run hard to come by.",
            "A testing session for the batters — survival was as important as scoring.",
            "Discipline in the field restricted the batting side to a below-par rate.",
        ]))
    else:
        lines.append(random.choice([
            "A session of extreme bowling dominance — the batting side were under the pump all day.",
            "The bowlers were virtually unplayable, extracting movement and turn throughout.",
            "A miserable session for the bat — the pitch and conditions did the bowlers every favour.",
        ]))

    # Wicket narrative
    if wkts_fell == 0:
        lines.append(random.choice([
            "No wickets fell — the batting side will be pleased with their discipline.",
            "The partnership(s) held firm, denying the bowlers any reward.",
            "A clean session for the batting side — not a single wicket lost.",
        ]))
    elif wkts_fell >= 6:
        lines.append(random.choice([
            f"A catastrophic collapse saw {wkts_fell} wickets fall in quick succession — the dressing room will be shaking.",
            f"The bowling side ran through the order, taking {wkts_fell} wickets to wreck the innings.",
            f"{wkts_fell} wickets tumbled in a remarkable session — the tail is now well and truly exposed.",
        ]))
    elif wkts_fell >= 4:
        lines.append(random.choice([
            f"{wkts_fell} wickets in the session tipped the balance firmly toward the bowling side.",
            f"A damaging session — {wkts_fell} wickets have put the batting team on the back foot.",
            f"Four wickets or more in a session is always significant — the bowling side will be confident.",
        ]))
    elif wkts_fell >= 2:
        lines.append(random.choice([
            f"{wkts_fell} wickets fell at key moments, keeping the bowling team in the game.",
            f"A couple of wickets in the session maintained the pressure for the fielding side.",
            f"The bowling side were rewarded for their patience with {wkts_fell} timely wickets.",
        ]))
    else:
        lines.append(random.choice([
            "One wicket in the session — a minor success that keeps the bowling side interested.",
            "A solitary wicket, but it may prove crucial given the match situation.",
            "Just the one wicket — the batting side largely had the better of the exchange.",
        ]))

    # Standout bowler
    if sess_bowlers:
        _, _, best_name, best_ovs, best_runs, best_wkts = sess_bowlers[0]
        if best_wkts >= 4:
            lines.append(f"**{best_name}** was simply outstanding — **{best_wkts}/{best_runs}** in {best_ovs} overs.")
        elif best_wkts >= 2:
            lines.append(f"**{best_name}** led the attack with {best_wkts} wickets for {best_runs} runs.")
        elif best_runs <= 12 and int(best_ovs.split(".")[0]) >= 5:
            lines.append(f"**{best_name}** was the standout in economy terms — miserly figures of {best_ovs}-{best_runs}-{best_wkts}.")

    # Pitch / weather flavour
    pitch = match.pitch
    weather = match.weather
    if weather in ("Heavy Rain", "Thunderstorm") and balls_used > 0:
        lines.append("Conditions were extremely tough — the wet outfield and overcast skies made it a bowler's paradise.")
    elif weather in ("Drizzle", "Light Rain"):
        lines.append("The drizzle throughout the session made conditions slippery and uncomfortable for the batters.")
    elif pitch in ("Turning", "Cracked", "Dusty") and match.day >= 3:
        lines.append(f"The {pitch.lower()} surface is taking more and more spin as the match wears on.")
    elif pitch in ("Green", "Damp") and match.current_innings_idx == 0:
        lines.append("The lush surface continued to offer the seamers generous movement throughout.")

    return "\n".join(f"> *{l}*" for l in lines)


def _render_test_session_embed(match: TestMatchObj, snap: dict) -> discord.Embed:
    """Session summary embed - replaces the old ASCII code-block output."""
    embed    = discord.Embed(color=0xFFFFFF)
    sess_nm  = _test_session_name(match, snap["session"])
    pink_tag = "<:pink:1518481735266996255> " if getattr(match, "pink_ball", False) else ""
    embed.title = f"🏏 {pink_tag}Day {snap['day']} · {sess_nm} Session"

    desc       = ""
    curr_inns  = match.innings_list
    snap_inns  = snap["innings"]

    for i, sdata in enumerate(snap_inns):
        if i >= len(curr_inns):
            break
        inn        = curr_inns[i]
        runs_added = inn.total_runs  - sdata["runs"]
        wkts_fell  = inn.wickets     - sdata["wkts"]
        balls_used = inn.total_balls - sdata["balls"]
        if balls_used == 0:
            continue

        ovs = f"{balls_used // 6}.{balls_used % 6}"
        rr  = round(runs_added / max(1, balls_used) * 6, 2)
        wkt_str = f"{wkts_fell} wkt{'s' if wkts_fell != 1 else ''}"

        completed = inn.is_complete and not sdata["complete"]
        if completed:
            status = "  ✅ *Declared*" if getattr(inn, "declared", False) else "  ✅ *All Out*"
        else:
            status = ""
        desc += f"### **{inn.batting_team['name']}**  ·  Innings {inn.innings_num}{status}\n"
        desc += f"Score: **{inn.total_runs}/{inn.wickets}** ({inn.overs_str} ov)"
        desc += f"  ·  +{runs_added} runs  ·  {wkt_str}  ·  {ovs} ov  ·  {rr} RPO\n"

        new_fow = inn.fow[sdata["fow_len"]:]
        if new_fow:
            desc += "```\n"
            for w in new_fow[:6]:
                desc += f"  {w}\n"
            desc += "```\n"

        # Session bowling figures
        snap_bowl = sdata.get("bowl_stats", {})
        sess_bowlers = []
        for p in inn.bowling_team["players"]:
            pn  = p["name"]
            old = snap_bowl.get(pn, {"balls": 0, "runs": 0, "wkts": 0})
            bs  = inn.bowling_stats[pn]
            db  = bs.balls_bowled  - old["balls"]
            dr  = bs.runs_conceded - old["runs"]
            dw  = bs.wickets_taken - old["wkts"]
            if db > 0:
                ovs = f"{db // 6}.{db % 6}"
                sess_bowlers.append((dw, -dr, pn, ovs, dr, dw))
        sess_bowlers.sort(reverse=True)
        if sess_bowlers:
            desc += "**Bowling:**\n```\n"
            desc += f"{'Name':<18} {'O':>5}  {'R':>4}  W\n"
            desc += "─" * 33 + "\n"
            for _, _, name, ovs, runs, wkts in sess_bowlers:
                desc += f"{name[:17]:<18} {ovs:>5}  {runs:>4}  {wkts}\n"
            desc += "```\n"

        commentary = _test_session_commentary(
            runs_added, wkts_fell, balls_used, rr,
            new_fow, sess_bowlers, match, inn
        )
        if commentary:
            desc += commentary + "\n"

        desc += "\n"

    # New innings started mid-session (carry-over)
    for i in range(snap["innings_count"], len(curr_inns)):
        inn = curr_inns[i]
        desc += f"### ✦ **{inn.batting_team['name']}**  ·  Innings {inn.innings_num} *(new innings)*\n"
        desc += f"Score: **{inn.total_runs}/{inn.wickets}** ({inn.overs_str} ov)\n\n"

    if match.follow_on_enforced:
        desc += "⚠️ *Follow-on enforced*\n\n"

    # Lead/trail line
    inns = match.innings_list
    t1   = sum(i.total_runs for i in inns if i.batting_team["name"] == match.team1["name"])
    t2   = sum(i.total_runs for i in inns if i.batting_team["name"] == match.team2["name"])
    if t1 != t2:
        leading = match.team1["name"] if t1 > t2 else match.team2["name"]
        desc += f"-# {leading} lead by {abs(t1 - t2)} runs"
    else:
        desc += "-# Scores are level"

    embed.description = desc.strip()
    embed.set_footer(text=f"Pitch: {match.pitch}  ·  Weather: {match.weather}")
    return embed


def _render_test_innings_embed(match: TestMatchObj, inn_idx: int) -> discord.Embed:
    """Full innings scorecard embed - all batters with dismissals and all bowlers."""
    inn   = match.innings_list[inn_idx]
    rr    = round(inn.total_runs / max(1, inn.total_balls) * 6, 2)
    dec   = "(dec)" if inn.declared else ""
    embed = discord.Embed(
        title = f"📋 Innings {inn.innings_num} {dec}— {inn.batting_team['name']}",
        color = discord.Color.gold(),
    )

    potm  = _test_player_of_match(match)
    potm_line = f"⭐ **Player of the Match:** {potm}\n\n" if potm else ""
    total_line = f"**{inn.total_runs}/{inn.wickets}{dec}**  ({inn.overs_str} ov)  ·  RR: {rr}\n\n"

    # All batters
    bat_lines = []
    for p in inn.batting_team["players"]:
        st = inn.batting_stats[p["name"]]
        if st.balls_faced == 0 and st.dismissal == "not out":
            continue
        no  = "*" if st.dismissal == "not out" else ""
        dis = st.dismissal if st.dismissal == "not out" else st.dismissal[:22]
        bat_lines.append(f"{p['name'][:14]:<14}  {dis:<22}  {str(st.runs_scored)+no:>4}  {st.balls_faced:>4}")
    if inn.extras:
        bat_lines.append(f"{'Extras':<14}  {'':22}  {inn.extras:>4}")

    bat_block  = "**Batting**\n```\n"
    bat_block += f"{'Name':<14}  {'Dismissal':<22}  {'R':>4}  {'B':>4}\n"
    bat_block += "─" * 50 + "\n"
    bat_block += "\n".join(bat_lines) + "\n"
    bat_block += "```\n"

    # All bowlers
    bowl_lines = []
    for p in inn.bowling_team["players"]:
        st = inn.bowling_stats[p["name"]]
        if st.balls_bowled == 0:
            continue
        eco = round(st.runs_conceded / st.balls_bowled * 6, 2)
        bowl_lines.append(
            f"{p['name'][:16]:<16}  {st.overs_str:>5}  {st.runs_conceded:>4}  {st.wickets_taken:>2}  {eco:>5.2f}"
        )

    bowl_block  = "**Bowling**\n```\n"
    bowl_block += f"{'Name':<16}  {'O':>5}  {'R':>4}  {'W':>2}  {'ECO':>7}\n"
    bowl_block += "─" * 40 + "\n"
    bowl_block += "\n".join(bowl_lines) + "\n"
    bowl_block += "```"

    embed.description = potm_line + total_line + bat_block + bowl_block
    return embed


def _test_potm_name(match):
    return (_test_player_of_match(match) or "").split(" (")[0]


def generate_test_summary_image(match: TestMatchObj) -> io.BytesIO:
    """Compact per-innings Test summary (rendered by test_image - previewable locally)."""
    return _ti_summary(match, _format_match_no_label("test"), _test_potm_name(match))


def generate_test_scorecard_image(match: TestMatchObj) -> io.BytesIO:
    """Full broadcast Test scorecard (rendered by test_image - previewable locally)."""
    return _ti_scorecard(match, _format_match_no_label("test"), _test_potm_name(match))


class TestScorecardView(discord.ui.View):
    """Navigate through per-innings scorecards after a Test match ends."""

    def __init__(self, match: TestMatchObj):
        super().__init__(timeout=300)
        self.match = match
        self.idx   = 0
        self._update_buttons()

    def _update_buttons(self):
        total = len(self.match.innings_list)
        self.prev_btn.disabled = (self.idx == 0)
        self.next_btn.disabled = (self.idx >= total - 1)
        self.page_btn.label    = f"Innings {self.idx + 1} / {total}"

    async def _navigate(self, interaction: discord.Interaction):
        try:
            embed = _render_test_innings_embed(self.match, self.idx)
            self._update_buttons()
            await interaction.response.edit_message(embed=embed, view=self)
        except Exception as e:
            try:
                await interaction.response.send_message(f"❌ Could not load scorecard: {e}", ephemeral=True)
            except Exception:
                pass

    async def on_timeout(self):
        for item in self.children:
            item.disabled = True

    @discord.ui.button(label="◀ Prev", style=discord.ButtonStyle.secondary, row=0)
    async def prev_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.idx -= 1
        await self._navigate(interaction)

    @discord.ui.button(label="Innings 1 / ?", style=discord.ButtonStyle.secondary, disabled=True, row=0)
    async def page_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer()

    @discord.ui.button(label="Next ▶", style=discord.ButtonStyle.secondary, row=0)
    async def next_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.idx += 1
        await self._navigate(interaction)


class TestImageToggleView(discord.ui.View):
    """Switch the result graphic between the compact Summary and the Full Scorecard."""
    def __init__(self, match: TestMatchObj):
        super().__init__(timeout=900)
        self.match = match

    async def _swap(self, interaction, full, fname):
        try:
            # Answer within Discord's 3 seconds first: the image may wait behind other renders.
            await interaction.response.defer()
            if full:
                buf = await run_render(generate_test_scorecard_image, self.match)
            else:
                buf = await run_render(generate_test_summary_image, self.match)
            file = discord.File(fp=buf, filename=fname)
            await interaction.edit_original_response(attachments=[file], view=self)
        except Exception as e:
            print(f"Test image toggle failed: {e}")
            try:
                await interaction.followup.send("⚠️ Couldn't switch the view.", ephemeral=True)
            except Exception:
                pass

    @discord.ui.button(label="Summary", style=discord.ButtonStyle.primary, emoji="📊")
    async def summary(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._swap(interaction, False, "test_summary.png")

    @discord.ui.button(label="Full Scorecard", style=discord.ButtonStyle.secondary, emoji="📋")
    async def full(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._swap(interaction, True, "test_full.png")


async def _test_finish_match(match: TestMatchObj, channel_id: int, channel):
    """Post a Test result, advancing the counter unless this is a player test."""
    if not getattr(match, "is_player_test", False):
        _increment_match_count("test")
        try:
            await asyncio.to_thread(gstats.record_test_match, match)
        except Exception as _gs_err:
            print(f"Global stats record failed (test): {_gs_err}")
        try:
            await asyncio.to_thread(cstats.record_test_match, match)
        except Exception as _cs_err:
            print(f"Conditions stats record failed (test): {_cs_err}")
    result_text = match.result or "Match Drawn"
    try:
        file = discord.File(fp=await run_render(generate_test_summary_image, match), filename="test_summary.png")
        await channel.send(
            f"🏆 **Test Match Complete · {result_text}**\n"
            f"-# 📊 Summary shown — tap **Full Scorecard** for the detailed card.",
            file=file, view=TestImageToggleView(match)
        )
    except Exception as _e:
        print(f"Test summary image failed: {_e}")
        await channel.send(f"🏆 **Test Match Result:** {result_text}")

    # Interactive per-innings scorecard navigator. A failed post must NOT skip the pop below,
    # or the finished Test stays stuck in active_test_matches (channel/`cv livematches` clogged).
    scorecard_msg = None
    try:
        view  = TestScorecardView(match)
        embed = _render_test_innings_embed(match, 0)
        scorecard_msg = await channel.send("📋 **Full Scorecard** — use the arrows to browse innings:", embed=embed, view=view)
    except Exception as _sc_err:
        print(f"Test full-scorecard post failed (finalising anyway): {_sc_err}")

    if channel.guild:
        log_channel_id = get_match_log_channel(str(channel.guild.id))
        if log_channel_id:
            try:
                log_channel = bot.get_channel(int(log_channel_id))
                if log_channel:
                    log_file = discord.File(fp=await run_render(generate_test_summary_image, match), filename="test_summary.png")
                    t1 = match.team1["name"]
                    t2 = match.team2["name"]
                    _cardlink = f"\n🔗 Scorecard: {scorecard_msg.jump_url}" if scorecard_msg else ""
                    await log_channel.send(
                        f"📋 **Match Log** · {t1} vs {t2} · <#{channel.id}>{_cardlink}",
                        file=log_file
                    )
            except Exception as _log_err:
                print(f"Test match log send failed: {_log_err}")

    active_test_matches.pop(channel_id, None)

    # Tournament Test: hand the finished match to the same listener a T20/ODI match
    # uses, so the fixture is marked completed and stats/points/injuries are recorded.
    # Dispatched last, after the channel is free, mirroring the limited-overs path.
    if getattr(match, "tournament_server_id", None):
        bot.dispatch("tournament_match_complete", match, channel)


def _split_text_chunks(text: str, limit: int = 4000) -> list:
    """Break a string into chunks of at most `limit` chars, splitting on newlines."""
    chunks = []
    while len(text) > limit:
        idx = text.rfind("\n", 0, limit)
        if idx == -1:
            idx = limit
        chunks.append(text[:idx])
        text = text[idx:].lstrip("\n")
    if text:
        chunks.append(text)
    return chunks


class TestMultipleOversModal(discord.ui.Modal, title="Simulate Multiple Overs"):
    overs_input = discord.ui.TextInput(
        label="Number of overs to simulate (1–30)",
        placeholder="e.g. 10",
        min_length=1,
        max_length=2,
        required=True,
    )

    def __init__(self, match: TestMatchObj, channel_id: int, channel):
        super().__init__()
        self.match      = match
        self.channel_id = channel_id
        self.channel    = channel

    async def on_submit(self, interaction: discord.Interaction):
        try:
            n = int(self.overs_input.value.strip())
            if not (1 <= n <= 30):
                raise ValueError
        except ValueError:
            return await interaction.response.send_message(
                "❌ Enter a whole number between 1 and 30.", ephemeral=True
            )

        await interaction.response.defer()
        match      = self.match
        inn_idx    = match.current_innings_idx

        verbose_text, innings_ended = await asyncio.to_thread(_test_sim_n_overs_verbose, match, n)

        if match.overs_in_session >= 30:
            match.advance_session()

        _test_post_innings_logic(match)

        if verbose_text:
            for chunk in _split_text_chunks(verbose_text):
                emb = discord.Embed(description=chunk, color=0x3498db)
                await self.channel.send(embed=emb)

        if match.result or match.day > 5:
            return await _test_finish_match(match, self.channel_id, self.channel)

        if innings_ended:
            await self.channel.send(embed=_render_test_innings_embed(match, inn_idx))

        await self.channel.send(embed=render_test_embed(match), view=TestSimView(match, self.channel_id))


def _bind_later_names():
    """Called by cricverse/__init__.py once every module has loaded: these
    names are defined in modules later in the load order."""
    global TestSimView
    from cricverse.test_match import TestSimView
