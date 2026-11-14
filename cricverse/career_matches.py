"""Debut, scenario and club career matches."""
import discord
import random
from cricverse.access import (
    CM, _sync_tier_role, career_clubs, career_condition, career_fielding, career_season, career_ui,
)
from cricverse.state import active_games, active_setups
from cricverse.guards import _touch_channel
from cricverse.models.match import ClubMatch, CricketMatch, InningsState, _is_bot_uid
from cricverse.views.over_hub import _career_turn, _end_career_broadcast, prompt_bowler_then_hub
from core.render_pool import run_render



# ---- CAREER MODE - INTERACTIVE DEBUT (reuses the real engine + BattingView) ----
# A 2-over batting trial: you open vs an AI academy attack and play it ball-by-ball
# exactly like a real match. Two guarded hooks (`is_debut`) reroute match-end to
# handle_debut_end - they no-op for every normal match (attr defaults to False).
_DEBUT_OVERS = 2
_DEBUT_TARGET = 16   # runs needed in the trial to pass


def _academy_player(name, bat, bowl, role, arch):
    return {"name": name, "bat": bat, "bowl": bowl, "role": role, "archetype": arch}


def _build_debut_teams(career, author_name):
    eng = CM.career_to_engine(career)
    you = _academy_player(author_name, eng["bat"], eng["bowl"], eng["role"], eng["archetype"])
    # You open; modest academy partners fill the order so the line-up is valid and a
    # single non-striker run-out doesn't abort the innings.
    partners = [_academy_player(f"Academy Partner {i+1}", 52 - i, 46, "Batter", "Standard")
                for i in range(10)]
    bat_team = {"name": f"{author_name}'s XI", "players": [you] + partners, "subs": [], "color": "#3BA55D"}
    # A fair academy attack scaled to a fresh OVR-60 rookie (~60-63).
    attack = [
        _academy_player("Academy Quick A",  28, 63, "Bowler_Pace",     "Standard"),
        _academy_player("Academy Quick B",  28, 61, "Bowler_Pace",     "Standard"),
        _academy_player("Academy Off-Spin", 28, 62, "Bowler_Spin_Off", "Standard"),
        _academy_player("Academy Leg-Spin", 28, 60, "Bowler_Spin_Leg", "Standard"),
        _academy_player("Academy Seamer",   34, 58, "All-Rounder_Pace", "Standard"),
        _academy_player("Academy Keeper",   48, 18, "Batter_WK",       "Standard"),
    ]
    while len(attack) < 11:
        attack.append(_academy_player(f"Academy Fielder {len(attack)}", 45, 25, "Batter", "Standard"))
    bowl_team = {"name": "Academy XI", "players": attack, "subs": [], "color": "#ED4245"}
    return bat_team, bowl_team


async def start_debut_match(channel, author, career):
    # A new career match must never inherit the previous match's broadcast
    # session: its stored card message belongs to a finished game, and
    # updating that instead of posting here would strand the buttons.
    _end_career_broadcast(getattr(channel, "id", None))

    if channel.id in active_games or channel.id in active_setups:
        await channel.send("❌ A match or setup is already running in this channel. Finish it (or `cv endmatch`) first.")
        return
    pname = career.get("username", author.display_name)
    bat_team, bowl_team = _build_debut_teams(career, pname)
    pitch = random.choice(["Flat", "Hard", "Green", "Dry"])
    match = CricketMatch(pname, "Academy XI", author.id, None,
                         bat_team, bowl_team, format_overs=_DEBUT_OVERS, pitch=pitch, weather="Clear")
    match.is_debut = True
    match.debut_user_id = author.id
    match.debut_player_name = pname
    match.batting_first_id = author.id   # you bat first
    match.bowling_first_id = None        # AI bowls (p2_id is None -> is_ai_game)
    match.innings1 = InningsState(bat_team, bowl_team)
    match.current_innings = match.innings1
    match.current_innings_num = 1
    active_games[channel.id] = match
    await channel.send(
        f"🎓 **ACADEMY TRIAL — {pname}**\n"
        f"🏟️ Pitch: **{pitch}**  ·  ⏱️ **{_DEBUT_OVERS} overs**  ·  🎯 Pass mark: **{_DEBUT_TARGET}+ team runs**\n"
        f"You're opening vs the academy attack — pick your shots ball-by-ball. "
        f"Put **{_DEBUT_TARGET}** on the board before you're out or the overs run out!"
    )
    await prompt_bowler_then_hub(channel, match)


async def handle_debut_end(interaction_context, match: CricketMatch):
    channel = interaction_context.channel if hasattr(interaction_context, "channel") else interaction_context
    active_games.pop(getattr(channel, "id", None), None)
    _end_career_broadcast(getattr(channel, "id", None))

    innings = match.current_innings
    bs = innings.batting_stats.get(match.debut_player_name)
    runs  = bs.runs_scored if bs else 0
    balls = bs.balls_faced if bs else 0
    fours = bs.fours if bs else 0
    sixes = bs.sixes if bs else 0
    out   = bool(bs and bs.dismissal != "not out")
    sr    = (runs / balls * 100) if balls else 0.0
    dism  = bs.dismissal if (bs and out) else "not out"

    career = CM.get_career(match.debut_user_id)
    if not career:
        await channel.send("⚠️ Couldn't find your career to finalize the debut.")
        return

    team = innings.total_runs
    overs_str = f"{innings.total_balls // 6}.{innings.total_balls % 6}"
    passed = team >= _DEBUT_TARGET
    line = (f"**Team {team}/{innings.wickets}** in {overs_str} ov  (needed {_DEBUT_TARGET}).\n"
            f"Your knock: **{runs}** ({balls}b · {fours}×4 · {sixes}×6 · SR {sr:.0f}) — *{dism}*.")

    if passed:
        # Record the official debut innings into lifetime stats (once).
        try:
            st = career.setdefault("stats", CM._blank_stats())["bat"]
            st["matches"] += 1; st["innings"] += 1; st["runs"] += runs; st["balls"] += balls
            st["fours"] += fours; st["sixes"] += sixes; st["hs"] = max(st["hs"], runs)
            st["not_outs" if not out else "outs"] += 1
            if runs >= 50:  st["fifties"]  += 1
            if runs >= 100: st["hundreds"] += 1
        except Exception:
            pass
        career["debut_done"] = True
        CM.quest_progress(career, "matches", 1)
        if runs: CM.quest_progress(career, "runs", runs)
        if fours: CM.quest_progress(career, "fours", fours)
        if sixes: CM.quest_progress(career, "sixes", sixes)
        CM.async_save_career(career)
        e = discord.Embed(
            title="✅ TRIAL PASSED — Welcome to the pros!",
            description=f"{line}\n\nYour official card is **unlocked**. Earn coins with `cv daily`, then `cv upgrade` to climb the tiers.",
            color=discord.Color.green())
        await channel.send(embed=e)
        await channel.send(file=discord.File(await run_render(career_ui.render_career_card, career), "career_card.png"))
        # Grant the starting tier role (Bronze) on debut so everyone has a role from day one.
        try:
            guild = getattr(channel, "guild", None)
            member = guild.get_member(match.debut_user_id) if guild else None
            if member:
                await _sync_tier_role(guild, member, career)
        except Exception:
            pass
    else:
        e = discord.Embed(
            title="❌ TRIAL FAILED",
            description=f"{line}\n\nYou needed **{_DEBUT_TARGET}+** team runs. Run `cv debut` to try again.",
            color=discord.Color.red())
        await channel.send(embed=e)


# ---- CAREER MODE - INTERACTIVE SCENARIO (solo, difficult, small reward + quests) ----
_SCENARIO_DEFS = [("Quickfire", 2), ("Run Chase", 3), ("Pressure Cooker", 4)]


def _scenario_player_team(career, pname, roles_are_field=False):
    eng = CM.career_to_engine(career)
    you = _academy_player(pname, eng["bat"], eng["bowl"], eng["role"], eng["archetype"])
    if roles_are_field:   # bowling scenario: you + fielders (you bowl every over)
        rest = [_academy_player(f"Fielder {i+1}", 42, 30, "Batter", "Standard") for i in range(10)]
    else:                 # batting scenario: partners rated the SAME as you
        rest = [_academy_player(f"Partner {i+1}", eng["bat"], eng["bowl"], "Batter", "Standard") for i in range(5)]
    return {"name": f"{pname}'s XI", "players": [you] + rest, "subs": [], "color": "#3BA55D"}


def _challenge_attack(lvl, rlo=8, rhi=16):
    def bw(name, role):
        return _academy_player(name, 24, min(95, lvl + random.randint(rlo, rhi)), role, "Standard")
    a = [bw("Pace Ace", "Bowler_Pace"), bw("New-Ball Quick", "Bowler_Pace"),
         bw("Off-Spinner", "Bowler_Spin_Off"), bw("Leg-Spinner", "Bowler_Spin_Leg"),
         bw("Seamer", "All-Rounder_Pace"), _academy_player("Keeper", 44, 18, "Batter_WK", "Standard")]
    while len(a) < 11:
        a.append(_academy_player(f"Fielder {len(a)}", 40, 22, "Batter", "Standard"))
    return {"name": "Challenge XI", "players": a, "subs": [], "color": "#ED4245"}


def _challenge_batting(lvl, rlo=8, rhi=16):
    def bt(name, role="Batter"):
        return _academy_player(name, min(95, lvl + random.randint(rlo, rhi)), 24, role, "Aggressor")
    b = [bt("C. Opener"), bt("S. Opener"), bt("T. No.3"), bt("M. No.4"),
         bt("F. Finisher", "Batter"), bt("WK Bat", "Batter_WK")]
    while len(b) < 11:
        b.append(_academy_player(f"Tail {len(b)}", 40, 60, "Bowler_Pace", "Standard"))
    return {"name": "Challenge XI", "players": b, "subs": [], "color": "#ED4245"}


async def start_scenario_match(channel, author, career, mode="bat", difficulty="medium"):
    # A new career match must never inherit the previous match's broadcast
    # session: its stored card message belongs to a finished game, and
    # updating that instead of posting here would strand the buttons.
    _end_career_broadcast(getattr(channel, "id", None))

    if channel.id in active_games or channel.id in active_setups:
        # The entry fee was charged at the confirm step - refund it, don't eat it.
        career["coins"] += CM.SCENARIO_ENTRY_FEE
        CM.async_save_career(career)
        return await channel.send("❌ A match or setup is already running here — entry fee refunded. Finish it (or `cv endmatch`) first.")
    pname = career.get("username", author.display_name)
    eng = CM.career_to_engine(career)
    title, overs = random.choice(_SCENARIO_DEFS)
    pitch = random.choice(["Flat", "Hard", "Green", "Dry", "Bouncy"])
    diff = CM.SCENARIO_DIFFS.get(difficulty, CM.SCENARIO_DIFFS["medium"])
    rlo, rhi = diff["rlo"], diff["rhi"]
    dlabel = diff["label"]
    opp_desc = "matched" if difficulty == "easy" else ("strong" if difficulty == "medium" else "elite")

    if mode == "bowl":
        you_team = _scenario_player_team(career, pname, roles_are_field=True)
        opp = _challenge_batting(eng["bowl"], rlo, rhi)
        wkt_target = 2 if overs <= 3 else 3
        # team1 = your (bowling) side, team2 = Challenge XI (bats) - AI bats, you bowl.
        match = CricketMatch(pname, "Challenge XI", author.id, None, you_team, opp,
                             format_overs=overs, pitch=pitch, weather="Clear")
        match.batting_first_id = None          # AI bats
        match.bowling_first_id = author.id      # you bowl
        match.innings1 = InningsState(opp, you_team)
        match.scenario_wkt_target = wkt_target
        intro = (f"🎳 **SCENARIO — {title}**  ({overs} overs · BOWLING · **{dlabel}**)\n"
                 f"🎯 Take **{wkt_target}** wickets vs a {opp_desc} **Challenge XI**  ·  🏟️ {pitch}\n"
                 f"You bowl every over — pick your deliveries. Strike!")
    else:
        you_team = _scenario_player_team(career, pname)
        opp = _challenge_attack(eng["bat"], rlo, rhi)
        target = max(overs * 8, round(overs * (9 + max(0, eng["bat"] - 60) / 15.0)))
        match = CricketMatch(pname, "Challenge XI", author.id, None, you_team, opp,
                             format_overs=overs, pitch=pitch, weather="Clear")
        match.batting_first_id = author.id      # you bat
        match.bowling_first_id = None           # AI bowls
        match.innings1 = InningsState(you_team, opp)
        match.scenario_target = target
        intro = (f"🏏 **SCENARIO — {title}**  ({overs} overs · BATTING · **{dlabel}**)\n"
                 f"🎯 Chase **{target}** vs a {opp_desc} **Challenge XI**  ·  🏟️ {pitch}\n"
                 f"One innings — ends when you're out, the overs run out, or you reach the target.")

    match.is_scenario = True
    match.scenario_mode = mode
    match.scenario_difficulty = difficulty
    match.scenario_user_id = author.id
    match.scenario_player_name = pname
    match.scenario_title = title
    match.current_innings = match.innings1
    match.current_innings_num = 1
    active_games[channel.id] = match
    await channel.send(intro)
    await prompt_bowler_then_hub(channel, match)


async def handle_scenario_end(interaction_context, match: CricketMatch):
    channel = interaction_context.channel if hasattr(interaction_context, "channel") else interaction_context
    active_games.pop(getattr(channel, "id", None), None)
    _end_career_broadcast(getattr(channel, "id", None))
    innings = match.current_innings
    career = CM.get_career(match.scenario_user_id)
    if not career:
        return await channel.send("⚠️ Couldn't find your career to finalize the scenario.")
    ov = f"{innings.total_balls // 6}.{innings.total_balls % 6}"

    if getattr(match, "scenario_mode", "bat") == "bowl":
        ws = innings.bowling_stats.get(match.scenario_player_name)
        wkts = ws.wickets_taken if ws else 0
        conceded = ws.runs_conceded if ws else 0
        tgt = match.scenario_wkt_target
        passed = wkts >= tgt
        coins, capped, remaining = CM.scenario_complete(career, wickets=wkts, passed=passed, mode="bowl",
                                                        difficulty=getattr(match, "scenario_difficulty", "medium"))
        line = (f"Challenge XI **{innings.total_runs}/{innings.wickets}** in {ov} ov.\n"
                f"Your figures: **{wkts}/{conceded}** — needed **{tgt}** wickets.")
        title = (f"✅ SCENARIO CLEARED — {match.scenario_title}!" if passed
                 else f"❌ {match.scenario_title} — only {wkts}/{tgt} wickets")
    else:
        bs = innings.batting_stats.get(match.scenario_player_name)
        runs = bs.runs_scored if bs else 0
        balls = bs.balls_faced if bs else 0
        fours = bs.fours if bs else 0
        sixes = bs.sixes if bs else 0
        target = match.scenario_target
        passed = innings.total_runs >= target
        coins, capped, remaining = CM.scenario_complete(career, runs=runs, fours=fours, sixes=sixes, passed=passed, mode="bat",
                                                        difficulty=getattr(match, "scenario_difficulty", "medium"))
        line = (f"**Team {innings.total_runs}/{innings.wickets}** in {ov} ov (target {target}).\n"
                f"Your knock: **{runs}** ({balls}b · {fours}×4 · {sixes}×6).")
        title = (f"✅ SCENARIO CLEARED — {match.scenario_title}!" if passed
                 else f"❌ {match.scenario_title} — target missed")

    reward = (f"🪙 **+{coins}** coins  ·  {remaining} paid scenarios left today"
              if coins else "🪙 No coins (cap reached or fee forfeited) — still counts toward quests!")
    e = discord.Embed(title=title, description=f"{line}\n{reward}",
                      color=discord.Color.green() if passed else discord.Color.orange())
    e.set_footer(text="📜 Quest progress updated (claim with cv quests). Scenario stats are separate from cv stats.")
    await channel.send(embed=e)


class _ScenarioDiffSelect(discord.ui.Select):
    def __init__(self, owner):
        self._owner = owner                       # NOTE: `parent` is reserved by discord.ui
        opts = [
            discord.SelectOption(label="Medium", description="A strong Challenge XI", value="medium", emoji="🟡", default=True),
            discord.SelectOption(label="Easy", description="A matched, beatable Challenge XI", value="easy", emoji="🟢"),
            discord.SelectOption(label="Hard", description="An elite Challenge XI", value="hard", emoji="🔴"),
        ]
        super().__init__(placeholder="Difficulty: Medium", options=opts, row=0)

    async def callback(self, interaction):
        self._owner.difficulty = self.values[0]
        lbl = CM.SCENARIO_DIFFS[self.values[0]]["label"]
        self.placeholder = f"Difficulty: {lbl}"
        for o in self.options:
            o.default = (o.value == self.values[0])
        await interaction.response.edit_message(view=self._owner)


class ScenarioConfirmView(discord.ui.View):
    """Pick difficulty + Batting or Bowling, pay the entry fee, launch an interactive scenario."""
    def __init__(self, user_id):
        super().__init__(timeout=60)
        self.uid = user_id
        self.difficulty = "medium"
        self.add_item(_ScenarioDiffSelect(self))

    async def interaction_check(self, interaction):
        if interaction.user.id != self.uid:
            await interaction.response.send_message("This isn't your scenario.", ephemeral=True)
            return False
        return True

    async def _start(self, interaction, mode):
        career = CM.get_career(self.uid)
        if not career:
            return await interaction.response.edit_message(content="❌ No career found.", view=None)
        if interaction.channel.id in active_games or interaction.channel.id in active_setups:
            return await interaction.response.edit_message(content="❌ A match is already running in this channel.", view=None)
        fee = CM.SCENARIO_ENTRY_FEE
        if career["coins"] < fee:
            return await interaction.response.edit_message(
                content=f"❌ Not enough coins — entry fee is **{fee}** 🪙 (you have {career['coins']:,}).", view=None)
        career["coins"] -= fee
        CM.async_save_career(career)
        dlabel = CM.SCENARIO_DIFFS.get(self.difficulty, CM.SCENARIO_DIFFS["medium"])["label"]
        await interaction.response.edit_message(
            content=f"🎟️ Entry fee paid (−{fee} 🪙). Starting your **{dlabel}** "
                    f"**{'bowling' if mode=='bowl' else 'batting'}** scenario…", view=None)
        await start_scenario_match(interaction.channel, interaction.user, career, mode, self.difficulty)

    @discord.ui.button(label="Bat", style=discord.ButtonStyle.success, emoji="🏏", row=1)
    async def bat(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._start(interaction, "bat")

    @discord.ui.button(label="Bowl", style=discord.ButtonStyle.primary, emoji="🎳", row=1)
    async def bowl(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self._start(interaction, "bowl")

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary, row=1)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.edit_message(content="🚫 Scenario cancelled — no fee charged.", view=None)


# ---- CAREER MODE - CLUB MATCH (Phase 4.2): interactive, captain-controlled PvP ----
# Both XIs are built from the joiners' careers. The top-OVR player on each side is
# the captain who plays the match for their team. Reuses the full interactive engine
# (toss -> innings -> BattingView / bowling views). `is_club` keeps it interactive-only
# (no Sim hub); `max_wickets` makes short-sided sides go all-out correctly.
def _build_club_team(players, name, color):
    eng, seen = [], {}
    for p in players:
        c = p["career"] if p.get("is_bot") else CM.get_career(p["id"])
        if not c:
            continue
        e = CM.career_to_engine(c)
        e["owner_id"] = p["id"]
        if p.get("is_bot"):
            e["is_bot"] = True
        # Carry the fielding numbers onto the engine player. The engine ignores
        # them; the catch/run-out prompts read them back mid-match.
        if career_fielding is not None:
            try:
                career_fielding.attach_ratings(e, c)
            except Exception:
                pass
        nm = e["name"]                       # engine stats key by name - keep them unique per team
        if nm in seen:
            seen[nm] += 1
            e["name"] = f"{nm} ({seen[nm]})"
        else:
            seen[nm] = 1
        eng.append(e)
    return {"name": name, "players": eng, "subs": [], "color": color}


_SEASON_FIRST = ["A.", "R.", "S.", "M.", "K.", "D.", "V.", "J.", "P.", "N.", "T.", "G."]
_SEASON_LAST = ["Rao", "Bhatt", "Nayar", "Doshi", "Kohli", "Menon", "Sethi", "Ahuja",
                "Rawat", "Jadeja", "Pillai", "Chopra", "Iyer", "Bose", "Grewal"]


def _season_ai_player(rating, rng, role, idx):
    """One AI teammate or opponent as an engine player dict.

    Built straight in engine shape rather than as a fake career: nothing about
    these players needs to persist, and they never earn anything.
    """
    spread = rng.randint(-8, 8)
    bat = max(35, min(97, rating + spread + (6 if "Batter" in role else -6)))
    bowl = max(30, min(97, rating - spread + (8 if "Bowler" in role else -4)))
    name = f"{rng.choice(_SEASON_FIRST)} {rng.choice(_SEASON_LAST)}"
    return {
        "name": name, "bat": bat, "bowl": bowl, "role": role,
        "archetype": rng.choice(["Aggressor", "Anchor", "Standard", "Finisher"]),
        "is_bot": True, "owner_id": -(2000 + idx),
        "field_rating": max(35, min(95, rating + rng.randint(-10, 10))),
        "catch_rating": max(35, min(95, rating + rng.randint(-10, 10))),
        "throw_rating": max(35, min(95, rating + rng.randint(-10, 10))),
    }


def _season_squad(rating, rng, n, start_idx):
    roles = ["Batter", "All-Rounder_Pace", "Bowler_Pace", "All-Rounder_Spin",
             "Bowler_Spin_Off", "Batter", "Bowler_Pace"]
    out, seen = [], {}
    for i in range(n):
        p = _season_ai_player(rating, rng, roles[i % len(roles)], start_idx + i)
        # engine stats key on name, so keep them unique within the match
        if p["name"] in seen:
            seen[p["name"]] += 1
            p["name"] = f"{p['name']} ({seen[p['name']]})"
        else:
            seen[p["name"]] = 1
        out.append(p)
    return out


async def start_story_match(channel, author, career, fixture, mode="pathway"):
    """Play one solo fixture against an AI side.

    This is the PATHWAY's match system: you plus AI team-mates against an AI
    opponent, driven by the same interactive machinery as a PvP club match (toss,
    openers, DRS, fielding, payout) so nothing is reimplemented.

    Club cricket has no fixtures of its own - a club contract pays you for the
    normal `cv cm` matches instead - so this is only ever called for the pathway.
    """
    _end_career_broadcast(getattr(channel, "id", None))
    if channel.id in active_games or channel.id in active_setups:
        await channel.send("❌ A match is already running in this channel. Finish it (or `cv endmatch`) first.")
        return

    season_no = career.get("season_no", 1)
    rng = random.Random(f"{career.get('_id')}:{mode}:{season_no}:{fixture['round']}")
    per_side = int(fixture.get("per_side", 4))
    overs = int(fixture.get("overs", 5))
    club_name = career_season.squad_name(career) or "Club XI"

    you = CM.career_to_engine(career)
    you["owner_id"] = author.id
    if career_fielding is not None:
        try:
            career_fielding.attach_ratings(you, career)
        except Exception:
            pass

    mate_rating = max(40, min(95, fixture["strength"] - 3))
    team_you = {"name": club_name, "subs": [], "color": "#3BA55D",
                "players": [you] + _season_squad(mate_rating, rng, per_side - 1, 0)}
    team_opp = {"name": fixture["opponent"], "subs": [], "color": "#ED4245",
                "players": _season_squad(fixture["strength"], rng, per_side, 50)}

    opp_cap_id = team_opp["players"][0]["owner_id"]
    pitch = rng.choice(["Flat", "Hard", "Green", "Dry", "Dusty", "Bouncy"])
    match = ClubMatch(career.get("username", author.display_name), fixture["opponent"],
                      author.id, opp_cap_id, team_you, team_opp,
                      format_overs=overs, pitch=pitch, weather="Clear")
    match.is_club = True
    match.is_season = True          # a pathway fixture
    match.story_fixture = fixture
    match.manager_id = author.id
    match._caps = {team_you["name"]: author.id, team_opp["name"]: opp_cap_id}
    match._cap_a_id = author.id
    match._cap_b_id = opp_cap_id
    match.max_wickets = per_side
    match.bowler_quota = max(1, -(-overs // per_side))
    match._club_per_side = per_side

    if career_fielding is not None:
        try:
            career_fielding.setup(match, per_side >= career_fielding.MIN_PLAYERS_FOR_FIELDING)
        except Exception as _fe:
            print(f"season fielding setup failed: {_fe}")

    active_games[channel.id] = match
    _touch_channel(channel.id)

    venue = "home" if fixture.get("home") else "away"
    total = career_season.season_length(career)
    fee = career_season.match_fee(career)
    await channel.send(
        f"🏆 **{fixture['tournament'].upper()}**  ·  Season {season_no} · "
        f"Match {fixture['round']}/{total}\n"
        f"🏟️ **{club_name}** vs **{fixture['opponent']}** ({venue})\n"
        f"🌱 {pitch}  ·  ⏱️ {overs} overs  ·  {per_side}-a-side  ·  "
        f"opposition rated **{fixture['strength']}**  ·  fee **{fee}** 🪙")
    # The opposition captain is a bot, so the toss auto-resolves.
    await _club_begin_toss(channel, match)


async def start_season_match(channel, author, career, fixture):
    """Backwards-compatible alias for a pathway fixture."""
    return await start_story_match(channel, author, career, fixture, mode="pathway")


async def _club_match_payout(channel, match):
    """Phase 4.3 - pay coins + record lifetime stats for every HUMAN player after a
    club match. Bots earn nothing. Winner's side gets the victory bonus."""
    inns = [i for i in (match.innings1, match.innings2) if i]
    target = getattr(match, "target", match.innings1.total_runs + 1)
    inn2 = match.innings2
    tiebreak = getattr(match, "tiebreak_winner_name", None)
    if tiebreak:
        winner = tiebreak   # scores were tied, but a Super Over decided it
    elif inn2 and inn2.total_runs >= target:
        winner = inn2.batting_team["name"]
    elif inn2 and inn2.total_runs == target - 1:
        winner = None   # tie
    else:
        winner = match.innings1.batting_team["name"]

    def _inn(team_name, role):
        for i in inns:
            if role == "bat" and i.batting_team["name"] == team_name: return i
            if role == "bowl" and i.bowling_team["name"] == team_name: return i
        return None

    lines = []
    for team in (match.team1, match.team2):
        tn = team["name"]
        bat_inn, bowl_inn = _inn(tn, "bat"), _inn(tn, "bowl")
        won = (winner == tn)
        for p in team["players"]:
            oid = p.get("owner_id")
            if p.get("is_bot") or oid is None or oid < 0:
                continue
            career = CM.get_career(oid)
            if not career:
                continue
            bs = bat_inn.batting_stats.get(p["name"]) if bat_inn else None
            ws = bowl_inn.bowling_stats.get(p["name"]) if bowl_inn else None
            runs = bs.runs_scored if bs else 0
            balls = bs.balls_faced if bs else 0
            fours = bs.fours if bs else 0
            sixes = bs.sixes if bs else 0
            out = bool(bs and bs.dismissal != "not out")
            batted = bool(bs and (balls > 0 or out))
            wkts = ws.wickets_taken if ws else 0
            b_balls = ws.balls_bowled if ws else 0
            b_runs = ws.runs_conceded if ws else 0
            fifties = 1 if 50 <= runs < 100 else 0
            hundreds = 1 if runs >= 100 else 0

            coins = CM.award_match_earnings(career, runs=runs, fifties=fifties, hundreds=hundreds,
                                            wickets=wkts, won=won, is_real_match=True)
            try:
                st = career.setdefault("stats", CM._blank_stats())
                b = st["bat"]
                b["matches"] += 1
                if batted:
                    b["innings"] += 1
                    b["not_outs" if not out else "outs"] += 1
                    b["runs"] += runs; b["balls"] += balls; b["fours"] += fours; b["sixes"] += sixes
                    b["hs"] = max(b["hs"], runs)
                    b["fifties"] += fifties; b["hundreds"] += hundreds
                bw = st["bowl"]
                bw["balls"] += b_balls; bw["runs"] += b_runs; bw["wickets"] += wkts
                if wkts > bw.get("best_w", 0) or (wkts == bw.get("best_w", 0) and b_runs < bw.get("best_r", 999)):
                    bw["best_w"] = wkts; bw["best_r"] = b_runs
                club = career.setdefault("club", {"played": 0, "won": 0})
                club["played"] += 1
                if won:
                    club["won"] += 1
            except Exception:
                pass

            # Route the result to whichever system this fixture belongs to. A plain
            # PvP club match (cv cm) belongs to neither: it pays coins and lifetime
            # stats only, and must not quietly advance someone's season.
            opp = match.team2["name"] if team is match.team1 else match.team1["name"]
            # A PvP club match (`cv cm`) IS the club season: it is the only thing
            # that draws a club wage. Pathway fixtures never touch club cricket.
            if career_clubs is not None and not getattr(match, "is_season", False):
                try:
                    res = career_clubs.record_match(
                        career, runs=runs, balls=balls, wickets=wkts,
                        balls_bowled=b_balls, won=won, opponent=opp,
                        fifties=fifties, hundreds=hundreds, coins=coins)
                    if res.get("wage"):
                        lines.append(f"💼 **{career.get('username','')}** — club wage "
                                     f"**{res['wage']}** 🪙 from "
                                     f"**{career_clubs.current_club(career) or 'their club'}**.")
                    elif not career_clubs.contract(career):
                        lines.append(f"-# 💤 {career.get('username','')} has no club — "
                                     f"`cv clubs` then `cv sign <club_id>` to get paid a wage.")
                    if res.get("season_done"):
                        lines.append(
                            f"🏁 Club season {res['season']} done (grade {res['grade']}) — "
                            f"standing **{res['standing_before']} → {res['standing_after']}**. "
                            f"`cv offers` for next season's contracts.")
                except Exception as _club_err:
                    print(f"club season update failed: {_club_err}")

            if career_season is not None and getattr(match, "is_season", False):
                try:
                    res = career_season.record_match(
                        career, runs=runs, balls=balls, wickets=wkts,
                        balls_bowled=b_balls, won=won, opponent=opp,
                        fifties=fifties, hundreds=hundreds, coins=coins)
                    career_season.track_peak(career)
                    if res.get("fee"):
                        lines.append(f"💼 **{career.get('username','')}** — match fee "
                                     f"**{res['fee']}** 🪙 "
                                     f"({res.get('level', {}).get('tournament', '')}).")
                    if res.get("season_done"):
                        aw = ", ".join(res.get("awards") or []) or "no awards"
                        lines.append(
                            f"🏁 **{career.get('username','')}** finished "
                            f"**{res['from_level']['tournament']}** season {res['season']} "
                            f"(grade {res['grade']}) — {aw}.")
                        verdict = res.get("verdict")
                        if verdict == "promoted":
                            lines.append(f"📈 **SELECTED!** {career.get('username','')} moves up to "
                                         f"**{res['to_level']['tournament']}**.")
                        elif verdict == "dropped":
                            lines.append(f"📉 **Dropped.** Back to "
                                         f"**{res['to_level']['tournament']}** for next season.")
                        elif verdict == "knocking":
                            lines.append(f"👀 Selectors noticed — but "
                                         f"**{res['to_level']['tournament']}** wants a reputation of "
                                         f"**{res['to_level'].get('min_rep')}** "
                                         f"(you're on {res.get('rating_after')}).")
                        else:
                            lines.append(f"➡️ Retained in **{res['to_level']['tournament']}**.")
                        if res.get("retire_due"):
                            lines.append(f"🕰️ Age {career_season.story_age(career)} — "
                                         f"`cv retire` when ready.")
                except Exception as _season_err:
                    print(f"season update failed: {_season_err}")

            # Player condition: this match's work feeds form, drains fitness and
            # may leave a knock. Never allowed to break the payout.
            if career_condition is not None:
                try:
                    career_condition.record_innings(career, runs=runs, balls=balls,
                                                    wickets=wkts, balls_bowled=b_balls,
                                                    out=out)
                    injury = career_condition.record_workload(career, balls_faced=balls,
                                                              balls_bowled=b_balls)
                    if injury:
                        lines.append(f"🩹 **{career.get('username','')}** picked up a "
                                     f"**{injury['type']}** — out for {injury['matches_left']} match(es).")
                except Exception as _cond_err:
                    print(f"condition update failed: {_cond_err}")
            # Daily-quest progress (claimed later via `cv quests`)
            CM.quest_progress(career, "matches", 1)
            if runs:           CM.quest_progress(career, "runs", runs)
            if wkts:           CM.quest_progress(career, "wickets", wkts)
            if won:            CM.quest_progress(career, "wins", 1)
            if fours:          CM.quest_progress(career, "fours", fours)
            if sixes:          CM.quest_progress(career, "sixes", sixes)
            if fifties:        CM.quest_progress(career, "fifties", 1)
            CM.async_save_career(career)
            tag = []
            if runs or batted: tag.append(f"{runs}{'*' if not out and batted else ''}")
            if wkts: tag.append(f"{wkts}w")
            lines.append(f"<@{oid}> **+{coins}**🪙" + (f" ({', '.join(tag)})" if tag else ""))

    if lines:
        head = f"🏆 **{winner} win!**" if winner else "🤝 **Match tied!**"
        await channel.send(f"💰 **Match Earnings** — {head}\n" + "  ·  ".join(lines))


async def start_club_match(channel, lobby, host):
    # A new career match must never inherit the previous match's broadcast
    # session: its stored card message belongs to a finished game, and
    # updating that instead of posting here would strand the buttons.
    _end_career_broadcast(getattr(channel, "id", None))

    a, b = lobby.team_a, lobby.team_b
    cap_a, cap_b = a[0], b[0]
    team1 = _build_club_team(a, f"{cap_a['name']}'s XI", "#3BA55D")
    team2 = _build_club_team(b, f"{cap_b['name']}'s XI", "#ED4245")
    if len(team1["players"]) < 2 or len(team2["players"]) < 2:
        active_games.pop(channel.id, None)
        return await channel.send("❌ Couldn't build the teams (a member may have deleted their career). Re-create the lobby.")

    pitch = random.choice(["Flat", "Hard", "Green", "Dry", "Dusty", "Bouncy"])
    match = ClubMatch(cap_a["name"], cap_b["name"], cap_a["id"], cap_b["id"],
                      team1, team2, format_overs=lobby.overs, pitch=pitch, weather="Clear")
    match.is_club = True
    match._caps = {team1["name"]: cap_a["id"], team2["name"]: cap_b["id"]}
    # All-out at squad size: the last batter bats ALONE (career-mode rule only).
    match.max_wickets = len(team1["players"])
    # Everyone's an all-rounder, so all can bowl - give each enough overs to cover the
    # innings (ceil(overs / squad)), else short sides run out of bowlers.
    match.bowler_quota = max(1, -(-lobby.overs // len(team1["players"])))
    match._cap_a_id = cap_a["id"]
    match._cap_b_id = cap_b["id"]
    match._club_per_side = lobby.per_side()

    # Fielding (catches + run-outs). Off automatically below three a side: with
    # two players there is nobody to assign the chance to.
    fielding_note = ""
    if career_fielding is not None:
        try:
            want = lobby.per_side() >= career_fielding.MIN_PLAYERS_FOR_FIELDING
            on, why = career_fielding.setup(match, want)
            if on:
                lists = "  ·  ".join(
                    f"**{t}**: {', '.join(n)}"
                    for t, n in (getattr(match, "fielders", {}) or {}).items())
                fielding_note = f"\n🧤 **Fielding ON** — {lists}"
            else:
                fielding_note = ("\n🧤 Fielding **off** — "
                                 + (why or f"needs {career_fielding.MIN_PLAYERS_FOR_FIELDING} a side"))
        except Exception as _fe:
            print(f"fielding setup failed: {_fe}")

    active_games[channel.id] = match

    # Both captains name their team first; the toss starts once both names are in.
    nview = ClubNameView(match, cap_a, cap_b)
    nview.message = await channel.send(
        f"🏟️ **CLUB MATCH** · 🌱 {pitch} · ⏱️ {lobby.overs} overs · {lobby.per_side()}-a-side"
        f"{fielding_note}\n"
        f"🧢 Captains <@{cap_a['id']}> & <@{cap_b['id']}> — tap **Name Your Team** to begin.\n"
        f"-# <@{cap_a['id']}>: ⌛   ·   <@{cap_b['id']}>: ⌛",
        view=nview)
    await nview.kickoff(channel)


def _apply_club_names(match, name_a, name_b):
    """Rename both club teams and rebuild the name->captain map (_cap_of keys on team name)."""
    name_a = " ".join(str(name_a or "").split()).strip()[:24] or "Team A"
    name_b = " ".join(str(name_b or "").split()).strip()[:24] or "Team B"
    if name_a.lower() == name_b.lower():
        name_b = (name_b + " B")[:24]
    match.team1["name"] = name_a
    match.team2["name"] = name_b
    match._caps = {name_a: match._cap_a_id, name_b: match._cap_b_id}


async def _club_begin_toss(channel, match):
    header = (
        f"🏟️ **CLUB MATCH — {match.team1['name']} vs {match.team2['name']}**\n"
        f"🌱 Pitch: **{match.pitch}**  ·  ⏱️ **{match.format_overs} overs**  ·  "
        f"{getattr(match, '_club_per_side', '')}-a-side\n"
        f"🧢 Captains: <@{match._cap_a_id}> vs <@{match._cap_b_id}>. Each player bats & bowls their own turn.\n")

    # Bots can't click: if either captain is a bot, auto-run the toss so the match
    # never stalls (a swap can legitimately hand a bot the captaincy).
    if _is_bot_uid(match._cap_a_id) or _is_bot_uid(match._cap_b_id):
        flip = random.choice(["Heads", "Tails"])
        match.toss_winner = random.choice([match.p1_id, match.p2_id])
        win_team = match.team1["name"] if match.toss_winner == match.p1_id else match.team2["name"]
        if _is_bot_uid(match.toss_winner):
            choice = random.choice(["Bat", "Bowl"])
            apply_toss_decision(match, choice)
            await channel.send(header + f"🪙 Coin lands **{flip}** — 🤖 **{win_team}** win the toss and **{choice.lower()} first**!")
            await prompt_club_openers(channel, match)
        else:
            await channel.send(header + f"🪙 Coin lands **{flip}** — **{win_team}** win the toss! <@{match.toss_winner}>, choose:",
                               view=TossDecisionView(match))
        return

    await channel.send(header + f"🪙 **Toss!** <@{match._cap_b_id}>, call the coin:",
                       view=TossCallView(match))


class ClubNameModal(discord.ui.Modal, title="Name Your Team"):
    tname = discord.ui.TextInput(label="Team Name", placeholder="e.g. Mumbai Strikers",
                                 min_length=2, max_length=24, required=True)

    def __init__(self, view, uid, default):
        super().__init__()
        self._view = view
        self._uid = uid
        if default:
            self.tname.default = str(default)[:24]

    async def on_submit(self, interaction):
        name = " ".join(str(self.tname.value).split()).strip()[:24] or "XI"
        await self._view.record(interaction, self._uid, name)


class ClubNameView(discord.ui.View):
    """After `cv startmatch`: both captains name their team, then the toss begins."""
    def __init__(self, match, cap_a, cap_b):
        super().__init__(timeout=300)
        self.match = match
        self.cap_a_id = cap_a["id"]
        self.cap_b_id = cap_b["id"]
        self.default_a = f"{cap_a['name']}'s XI"
        self.default_b = f"{cap_b['name']}'s XI"
        self.names = {}
        self.message = None
        self.done = False
        # Bots can't type - auto-name them with the default.
        if _is_bot_uid(self.cap_a_id): self.names[self.cap_a_id] = self.default_a
        if _is_bot_uid(self.cap_b_id): self.names[self.cap_b_id] = self.default_b

    async def kickoff(self, channel):
        if self.cap_a_id in self.names and self.cap_b_id in self.names:
            await self._finish(channel)     # both captains are bots -> straight to toss

    @discord.ui.button(label="🏷️ Name Your Team", style=discord.ButtonStyle.primary)
    async def name_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        uid = interaction.user.id
        if uid not in (self.cap_a_id, self.cap_b_id):
            return await interaction.response.send_message("❌ Only the two captains can name their teams.", ephemeral=True)
        default = self.default_a if uid == self.cap_a_id else self.default_b
        await interaction.response.send_modal(ClubNameModal(self, uid, self.names.get(uid, default)))

    async def record(self, interaction, uid, name):
        self.names[uid] = name
        await interaction.response.send_message(f"✅ Your team is **{name}**.", ephemeral=True)
        try:
            a_mark = f"**{self.names[self.cap_a_id]}**" if self.cap_a_id in self.names else "⌛"
            b_mark = f"**{self.names[self.cap_b_id]}**" if self.cap_b_id in self.names else "⌛"
            await self.message.edit(content=(
                f"🏟️ **CLUB MATCH** — name your teams!\n"
                f"-# <@{self.cap_a_id}>: {a_mark}   ·   <@{self.cap_b_id}>: {b_mark}"))
        except Exception:
            pass
        if self.cap_a_id in self.names and self.cap_b_id in self.names:
            await self._finish(self.message.channel if self.message else interaction.channel)

    async def _finish(self, channel):
        if self.done:
            return
        self.done = True
        self.stop()
        _apply_club_names(self.match, self.names.get(self.cap_a_id, self.default_a),
                          self.names.get(self.cap_b_id, self.default_b))
        try:
            if self.message:
                await self.message.edit(view=None)
        except Exception:
            pass
        await _club_begin_toss(channel, self.match)

    async def on_timeout(self):
        if self.done or not self.message:
            return
        try:
            await self.message.channel.send("⌛ Team-naming timed out — using default names.")
        except Exception:
            pass
        await self._finish(self.message.channel)


async def prompt_club_openers(interaction, match):
    """Batting captain picks the 2 opening batsmen at the start of an innings."""
    innings = match.current_innings
    cap_id = match.batting_captain_id()
    channel = interaction.channel if hasattr(interaction, 'channel') else interaction
    players = innings.batting_team["players"]

    if _is_bot_uid(cap_id):
        # Bot captain: open with the two best batsmen.
        idxs = sorted(sorted(range(len(players)), key=lambda i: players[i]["bat"], reverse=True)[:2])
        chosen = [players[i] for i in idxs]
        rest = [p for k, p in enumerate(players) if k not in idxs]
        innings.batting_team["players"][:] = chosen + rest
        innings.current_striker_idx = 0
        innings.current_non_striker_idx = 1
        innings.next_batter_idx = 2
        await channel.send(f"🤖 **{innings.batting_team['name']}** (bot) opens with **{chosen[0]['name']}** & **{chosen[1]['name']}**.")
        await prompt_bowler_then_hub(interaction, match)
        return

    view = discord.ui.View(timeout=300)
    opts = [discord.SelectOption(label=f"{p['name']}", description=f"{p['role'].split('_')[0]} · {p.get('archetype','')}".strip(" ·"),
                                 value=str(i)) for i, p in enumerate(players)]
    select = discord.ui.Select(placeholder="Pick your 2 opening batsmen…",
                               min_values=2, max_values=2, options=opts[:25])

    async def cb(inter):
        idxs = sorted(int(v) for v in select.values)
        chosen = [players[i] for i in idxs]
        rest = [p for k, p in enumerate(players) if k not in idxs]
        innings.batting_team["players"][:] = chosen + rest   # openers to slots 0,1
        innings.current_striker_idx = 0
        innings.current_non_striker_idx = 1
        innings.next_batter_idx = 2
        await inter.response.defer()
        await inter.message.edit(view=None)
        await channel.send(f"🏏 Openers: **{chosen[0]['name']}** & **{chosen[1]['name']}** to the middle.")
        await prompt_bowler_then_hub(inter, match)

    select.callback = cb
    view.add_item(select)

    async def icheck(inter):
        if inter.channel.id not in active_games or active_games[inter.channel.id] != match:
            await inter.response.send_message("❌ This match has ended.", ephemeral=True)
            return False
        if inter.user.id != cap_id and inter.user.id != getattr(match, "manager_id", None):
            await inter.response.send_message("❌ Only the batting captain picks the openers.", ephemeral=True)
            return False
        return True
    view.interaction_check = icheck

    await _career_turn(channel, match,
                       f"🧢 <@{cap_id}> (batting captain) — pick your **2 opening batsmen**:", view)


def _bind_later_names():
    """Called by cricverse/__init__.py once every module has loaded: these
    names are defined in modules later in the load order."""
    global TossCallView, TossDecisionView, apply_toss_decision
    from cricverse.views.setup import TossCallView, TossDecisionView, apply_toss_decision
