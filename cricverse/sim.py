"""Simulation routing and the automatic impact player."""
import random
from engine.odi_simulation import execute_ball_math_odi, get_smart_ai_bowler_odi
from engine.t20_simulation import execute_ball_math_t20, get_smart_ai_bowler_t20
from engine.test_simulation import TestMatch as TestMatchObj, simulate_match as _test_sim_match
from core import global_stats as gstats
from core import conditions_stats as cstats
from cricverse.models.match import BatterStats, BowlerStats, CricketMatch, InningsState


# ---- Simulation routing engine ----

def swap_impact_player(match: CricketMatch, team_id: int, out_name: str, in_player: dict):
    if team_id == 1:
        match.t1_impact_used = True
        match.t1_impact_sub_name = in_player["name"]
        match.t1_impact_out_name = out_name
        team = match.team1
    else:
        match.t2_impact_used = True
        match.t2_impact_sub_name = in_player["name"]
        match.t2_impact_out_name = out_name
        team = match.team2

    inn = match.current_innings
    if not inn:
        return

    is_batting = (inn.batting_team["name"] == team["name"])

    if is_batting:
        if in_player["name"] not in inn.batting_stats:
            insert_pos = getattr(inn, "next_batter_idx", len(inn.batting_team["players"]))
            inn.batting_team["players"].insert(insert_pos, in_player)
            inn.batting_stats[in_player["name"]] = BatterStats(in_player)

        b_stats = inn.batting_stats.get(out_name)
        if b_stats:
            if b_stats.dismissal == "not out" and b_stats.balls_faced == 0:
                b_stats.dismissal = "Subbed Out"
            elif b_stats.dismissal == "not out":
                b_stats.dismissal = "Retired (Sub)"
    else:
        if in_player["name"] not in inn.bowling_stats:
            if in_player not in inn.bowling_team["players"]:
                inn.bowling_team["players"].append(in_player)
            inn.bowling_stats[in_player["name"]] = BowlerStats(in_player)

        bw_stats = inn.bowling_stats.get(out_name)
        if bw_stats:
            bw_stats.is_subbed_out = True

# ---- Auto Impact Player (AI tactic, runs in direct sims + verbose only) ----
# The decision is driven by the team's SQUAD SHAPE, not the match situation:
#   Rule 1 - attack already complete (5+ genuine bowling options, none tagged no-bowl
#     'L') and a batter on the bench: spend the impact on batting so no bowler has to bat.
#     Fires the moment the next man due is a tail bowler. Batting SECOND, the bowler is
#     swapped straight out (no bowling left to do). Batting FIRST, the bench batter is
#     slotted in as the next man WITHOUT removing a bowler (every bowler is kept to defend
#     in the second innings) - the player subbed out is a top-order batter already dismissed.
#   Rule 2 - attack a bowler short (only 4 who can bowl) with a bowler on the bench: use
#     the impact to complete the attack. Batting first, bring the bowler on once the
#     team's batting is done (i.e. at their bowling innings). Bowling first, let the
#     frontline bowl a spell's worth of overs first, then bring the extra bowler on.

def _can_bowl(p):
    """A genuine bowling option - matches the engine's main-attack test: a bowler or a
    bowling all-rounder who is not tagged no-bowl ('L' / avoid_bowl)."""
    role = p.get("role", "")
    return ("Bowler" in role or "All-Rounder" in role) and not p.get("avoid_bowl")

def _is_pure_bowler(p):
    """A specialist bowler - bats in the tail, offers little with the bat."""
    return "Bowler" in p.get("role", "")

def _bowling_options(xi):
    return sum(1 for p in xi if _can_bowl(p))

def _impact_replace_batter(match: CricketMatch, team_num: int, idx: int, out_name: str, in_player: dict):
    """Rule 1 swap: put a bench batter in for a tail bowler at the same order slot, so the
    bowler never comes out to bat. The outgoing bowler leaves the match."""
    team = match.team1 if team_num == 1 else match.team2
    inn = match.current_innings
    team["players"][idx] = in_player
    inn.batting_stats[in_player["name"]] = BatterStats(in_player)
    setattr(match, f"t{team_num}_impact_used", True)
    setattr(match, f"t{team_num}_impact_sub_name", in_player["name"])
    setattr(match, f"t{team_num}_impact_out_name", out_name)
    msg = (f"🔄 **AI TACTIC:** {team['name']} uses IMPACT PLAYER! "
           f"**{in_player['name']}** IN for **{out_name}** - lengthening the batting.")
    match.last_commentary_prefix = msg + "\n" + getattr(match, "last_commentary_prefix", "")
    return msg

def _impact_insert_batter(match: CricketMatch, team_num: int, out_name: str, in_player: dict):
    """Rule 1 swap when BATTING FIRST: slot a bench batter in as the next man to the crease
    WITHOUT removing anyone from the XI - every bowler is kept to defend in the second
    innings. The named out player is a top-order batter who is already out (subbing him has
    no cost - he takes no further part either way), and the tail bowler he outranks is
    pushed down the order so he never has to bat."""
    team = match.team1 if team_num == 1 else match.team2
    inn = match.current_innings
    idx = inn.next_batter_idx
    team["players"].insert(idx, in_player)   # becomes the next man in; nobody removed
    inn.batting_stats[in_player["name"]] = BatterStats(in_player)
    setattr(match, f"t{team_num}_impact_used", True)
    setattr(match, f"t{team_num}_impact_sub_name", in_player["name"])
    setattr(match, f"t{team_num}_impact_out_name", out_name)
    msg = (f"🔄 **AI TACTIC:** {team['name']} uses IMPACT PLAYER! "
           f"**{in_player['name']}** IN for **{out_name}** - lengthening the batting.")
    match.last_commentary_prefix = msg + "\n" + getattr(match, "last_commentary_prefix", "")
    return msg

def _dismissed_batter(innings: InningsState):
    """The most recent SPECIALIST batsman already dismissed - the only kind of player subbed
    out when batting first. Never a bowler OR an all-rounder (both are bowling options kept
    for the second-innings defence) and never the keeper. If no pure batsman is out yet,
    returns None so the impact simply holds rather than sacrificing a bowling option."""
    seen = innings.batting_team["players"][:innings.next_batter_idx]
    for p in reversed(seen):
        st = innings.batting_stats.get(p["name"])
        if (st and st.dismissal not in ("not out", "Subbed Out", "Retired (Sub)")
                and not _can_bowl(p) and "WK" not in p.get("role", "")):
            return p["name"]
    return None

def _impact_add_bowler(match: CricketMatch, team_num: int, out_name: str, in_player: dict):
    """Rule 2 swap: sacrifice a spare batter to bring an extra bowler on. The bowler joins
    the attack now and bats at the tail of the order in the batting innings."""
    team = match.team1 if team_num == 1 else match.team2
    inn = match.current_innings
    roster = team["players"]
    for i, p in enumerate(roster):
        if p["name"] == out_name:
            del roster[i]
            break
    roster.append(in_player)
    inn.bowling_stats[in_player["name"]] = BowlerStats(in_player)
    setattr(match, f"t{team_num}_impact_used", True)
    setattr(match, f"t{team_num}_impact_sub_name", in_player["name"])
    setattr(match, f"t{team_num}_impact_out_name", out_name)
    msg = (f"🔄 **AI TACTIC:** {team['name']} uses IMPACT PLAYER! "
           f"**{in_player['name']}** IN for **{out_name}** - completing the attack.")
    match.last_commentary_prefix = msg + "\n" + getattr(match, "last_commentary_prefix", "")
    return msg

def _impact_spare_batter(match: CricketMatch, team_num: int):
    """The weakest specialist batter a team can afford to give up for a bowler - never the
    keeper, never one of the bowling options."""
    team = match.team1 if team_num == 1 else match.team2
    cands = [p for p in team["players"]
             if not _can_bowl(p) and "WK" not in p.get("role", "")]
    if not cands:
        return None
    return min(cands, key=lambda x: x["bat"])["name"]

def _plan_impact_batting_boost(match: CricketMatch, innings: InningsState, team_num: int, subs, batting_now):
    """Rule 1: the attack is complete, so spend the impact on batting. Fire the moment the
    next man due is a tail bowler, so no bowler has to bat. Batting second, the bowler is
    swapped straight out (no bowling left to do). Batting first, the bench batter is slotted
    in as the next man in and a top-order batter already dismissed is the one subbed out, so
    every bowler is kept for the second-innings defence.

    Returns a PLAN, applies nothing - a human-managed side gets shown the plan first."""
    if not batting_now:
        return None
    bat_subs = [s for s in subs if not _is_pure_bowler(s)] or subs
    best_sub = max(bat_subs, key=lambda x: x["bat"])
    players = innings.batting_team["players"]
    idx = innings.next_batter_idx
    upcoming = [p for p in players[idx:]
                if innings.batting_stats[p["name"]].dismissal == "not out"]
    if not upcoming:
        return None
    next_up = upcoming[0]   # == players[idx]: the next man to walk out
    if not (_is_pure_bowler(next_up) and best_sub["bat"] > next_up["bat"] + 8):
        return None
    if match.current_innings_num == 1:
        # Batting first: keep every bowler for the second innings - slot the batter in as the
        # next man and sub out a top-order batter who is already out.
        out_name = _dismissed_batter(innings)
        if not out_name:
            return None
        return {"team_num": team_num, "kind": "insert_batter", "out_name": out_name,
                "in_player": best_sub, "reason": "lengthening the batting"}
    # Batting second: no bowling left, so the tail bowler goes straight out.
    return {"team_num": team_num, "kind": "replace_batter", "out_name": next_up["name"],
            "in_player": best_sub, "reason": "lengthening the batting"}

def _plan_impact_complete_attack(match: CricketMatch, innings: InningsState, team_num: int, subs, batting_now):
    """Rule 2: the attack is a bowler short. Bring the bench bowler on, timed by whether
    the team is batting or bowling first. Returns a PLAN, applies nothing."""
    bowl_subs = [s for s in subs if _can_bowl(s)]
    if not bowl_subs:
        return None
    best_sub = max(bowl_subs, key=lambda x: x["bowl"])
    if batting_now:
        return None   # never weaken the batting mid-innings; act when the team bowls
    out_name = _impact_spare_batter(match, team_num)
    if not out_name:
        return None
    quota = max(1, (match.format_overs + 4) // 5)
    if match.current_innings_num == 1:
        # Bowling first: use the frontline first, then bring the extra bowler on the moment
        # one of them has bowled out his full spell (his quota) - guaranteed by the last 5
        # overs so the slot is never wasted.
        spell_done = False
        for p in innings.bowling_team["players"]:
            bs = innings.bowling_stats.get(p["name"])
            if bs is not None and bs.balls_bowled // 6 >= quota:
                spell_done = True
                break
        if not (spell_done or innings.total_balls >= match.max_balls - 30):
            return None
    # Batting first: the batting is done, bring the fifth bowler on straight away.
    return {"team_num": team_num, "kind": "add_bowler", "out_name": out_name,
            "in_player": best_sub, "reason": "completing the attack"}

def plan_ai_impact_swaps(match: CricketMatch, innings: InningsState):
    """Work out each side's impact move at this over boundary WITHOUT applying any of them.
    Returns a list of plan dicts (team_num / kind / out_name / in_player / reason).

    Called only from the over-by-over sim loops (direct sims, verbose and ball-by-ball), so
    it fires for any auto-simmed match - whether vs the AI or a human opponent (`cvm @user`).
    Interactive ball-by-ball play never calls it, leaving the impact to the manual button.
    A side that declined (or ignored) the offer is skipped for the rest of that innings: the
    trigger is squad SHAPE, so it stays true every over and would otherwise re-prompt at
    every single over break."""
    plans = []
    if not getattr(match, "impact_player", False): return plans

    for team_num in (1, 2):
        if getattr(match, f"t{team_num}_impact_used", False): continue
        if getattr(match, f"t{team_num}_impact_declined_inn", None) == match.current_innings_num: continue
        team = match.team1 if team_num == 1 else match.team2
        subs = getattr(match, f"t{team_num}_subs", [])
        if not subs: continue

        batting_now = (innings.batting_team["name"] == team["name"])
        if _bowling_options(team["players"]) >= 5:
            plan = _plan_impact_batting_boost(match, innings, team_num, subs, batting_now)
        else:
            plan = _plan_impact_complete_attack(match, innings, team_num, subs, batting_now)
        if plan:
            plans.append(plan)

    return plans

def prepare_second_innings_rosters(match: CricketMatch):
    """Settle every first-innings impact swap into the XIs before the second innings is
    built. Must run BEFORE innings 2 is constructed - that is where the batting order and
    the bowling options are read off the roster.

    A swap made during the first innings is left half-applied on purpose: the man going out
    keeps his slot (and his figures) in the innings that is being played, and the sub is
    simply added on the end. Carried into the second innings that list is wrong - the sub
    sat at 12 and never batted, while the player he replaced batted on. Here the sub takes
    the outgoing player's place in the order and the outgoing player leaves the match, so a
    side that spent its impact while bowling gets the sub in its top 11 when it bats.

    The first innings keeps a snapshot of the XI it actually played with, so its scorecard
    is untouched by the correction - which is why the second innings has to be built off
    `match.team1` / `match.team2` (the live XIs) rather than off the innings-1 teams."""
    inn1 = match.innings1
    if inn1 is not None:
        for attr in ("batting_team", "bowling_team"):
            t = getattr(inn1, attr, None)
            if t:
                snap = dict(t)
                snap["players"] = list(t["players"])
                setattr(inn1, attr, snap)

    for team_num in (1, 2):
        team = match.team1 if team_num == 1 else match.team2
        out_name = getattr(match, f"t{team_num}_impact_out_name", None)
        sub_name = getattr(match, f"t{team_num}_impact_sub_name", None)
        if not (team and out_name and sub_name):
            continue
        players = team["players"]
        names = [p["name"] for p in players]
        if out_name not in names:
            continue   # already fully applied (the swap replaced him in his slot)

        slot = names.index(out_name)
        sub = next((p for p in players if p["name"] == sub_name), None)
        if sub is not None and names.index(sub_name) < slot:
            slot -= 1   # the sub already sits above him, so the slot shifts up
        if sub is None:
            sub = next((p for p in getattr(match, f"t{team_num}_subs", [])
                        if p["name"] == sub_name), None)

        fixed = [p for p in players if p["name"] not in (out_name, sub_name)]
        if sub is not None:
            fixed.insert(min(slot, len(fixed)), sub)
        players[:] = fixed


def _live_team(match: CricketMatch, team):
    """The current XI dict for a team the innings is holding by name. Innings 1 keeps a
    snapshot of its rosters once the impact swaps are settled, so anything that starts a
    LATER innings (innings 2, a super over) has to resolve back to the live XI."""
    for t in (match.team1, match.team2):
        if t and team and t["name"] == team["name"]:
            return t
    return team


def build_second_innings(match: CricketMatch) -> InningsState:
    """The second innings, with every first-innings impact swap settled into the XIs."""
    prepare_second_innings_rosters(match)
    return InningsState(_live_team(match, match.innings1.bowling_team),
                        _live_team(match, match.innings1.batting_team))


def apply_impact_plan(match: CricketMatch, innings: InningsState, plan):
    """Execute one planned impact swap and return its announcement line. `next_batter_idx`
    is re-read here rather than taken from the plan: a plan can sit on screen for a few
    seconds waiting on the manager, and the roster slot is what the swap writes into."""
    team_num, out_name, in_player = plan["team_num"], plan["out_name"], plan["in_player"]
    if plan["kind"] == "insert_batter":
        return _impact_insert_batter(match, team_num, out_name, in_player)
    if plan["kind"] == "replace_batter":
        return _impact_replace_batter(match, team_num, innings.next_batter_idx, out_name, in_player)
    return _impact_add_bowler(match, team_num, out_name, in_player)

# Engine choice is by MATCH LENGTH, not an exact 50-over check: a DLS-reduced ODI
# (e.g. 48 or 40 overs) must KEEP ODI pacing - only a genuinely short match plays
# T20-style. The ODI engine scales its phases (powerplay/death) to max_balls.
_ODI_ENGINE_MIN_OVERS = 35

def get_smart_ai_bowler(innings, pitch, weather="Clear", format_overs=20):
    if format_overs >= _ODI_ENGINE_MIN_OVERS:
        return get_smart_ai_bowler_odi(innings, pitch, weather, format_overs)
    return get_smart_ai_bowler_t20(innings, pitch, weather, format_overs)

def execute_ball_math(match: CricketMatch):
    if match.format_overs >= _ODI_ENGINE_MIN_OVERS:
        return execute_ball_math_odi(match)
    return execute_ball_math_t20(match)

def _run_full_match_sync(match: CricketMatch):
    """Simulate a complete T20/ODI match synchronously (no Discord messages)."""
    # Headless sims must run in "whole_match" mode so the ball engine auto-promotes
    # the next batter on a wicket. In the default "interactive" mode a fallen wicket
    # only sets pending_next_batter (awaiting a UI pick), so nobody past the opening
    # pair ever bats - leaving only the top 2 batters with runs in stats/scorecard.
    match.simulation_mode = "whole_match"

    def _sim_innings(innings):
        while True:
            if innings.wickets >= 10 or innings.total_balls >= match.max_balls:
                break
            if match.current_innings_num == 2 and innings.total_runs >= getattr(match, "target", innings.total_runs + 1):
                break
            if innings.total_balls % 6 == 0 and not innings.over_log:
                bowler = get_smart_ai_bowler(innings, match.pitch, match.weather, match.format_overs)
                if not bowler:
                    break
                innings.current_bowler = bowler
            tb_before = innings.total_balls
            execute_ball_math(match)
            if innings.total_balls > tb_before and innings.total_balls % 6 == 0:
                innings.over_log.clear()
                innings.bouncers_in_over = 0
                innings.cutters_in_over = 0
                innings.mystery_bowled_this_over = False

    match.current_innings = match.innings1
    match.current_innings_num = 1
    _sim_innings(match.innings1)

    match.target = match.innings1.total_runs + 1
    match.innings2 = build_second_innings(match)
    match.current_innings = match.innings2
    match.current_innings_num = 2
    _sim_innings(match.innings2)

    # ACL has no ties - a tied ACL sim is decided by a Super Over. Other formats keep their
    # existing behavior (round-robin league ties share a point; knockouts fall back to team1),
    # so round-robin is completely unaffected.
    if (getattr(match, "tournament_type", None) == "acl"
            and match.innings2.total_runs == match.innings1.total_runs
            and not getattr(match, "is_super_over", False)):
        try:
            _sim_super_over(match)
        except Exception as _so_err:
            print(f"Sim super over failed, leaving tie for fallback: {_so_err}")

    # Headless sims never reach handle_innings_end, so global stats are folded in here.
    # A dummy data-farm match sets _defer_stats and records itself (batched) after the
    # loop, so we skip the per-match recorders for those.
    if not getattr(match, "_defer_stats", False):
        try:
            gstats.record_limited_overs_match(match)
        except Exception as _gs_err:
            print(f"Global stats record failed (sim): {_gs_err}")
        try:
            cstats.record_limited_overs_match(match)
        except Exception as _cs_err:
            print(f"Conditions stats record failed (sim): {_cs_err}")


def _run_full_test_sync(match):
    """Headless Test for `cvt sim` / `simall`. The Test engine records nothing itself
    (the live path does it in _test_finish_match), so fold in the same global/conditions
    stats `_run_full_match_sync` does - otherwise a simmed Test would silently skip them."""
    _test_sim_match(match)
    try:
        gstats.record_test_match(match)
    except Exception as _gs_err:
        print(f"Global stats record failed (test sim): {_gs_err}")
    try:
        cstats.record_test_match(match)
    except Exception as _cs_err:
        print(f"Conditions stats record failed (test sim): {_cs_err}")


def _test_innings_summary(match, team_name) -> str:
    """One side's Test innings in scorecard shorthand - '412 & 233/6d'. All-out innings
    drop the wickets (a Test card writes 412, not 412/10) and a declaration keeps its d."""
    parts = []
    for inn in match.innings_list:
        if inn.batting_team["name"] != team_name:
            continue
        s = str(inn.total_runs) if inn.wickets >= 10 else f"{inn.total_runs}/{inn.wickets}"
        if getattr(inn, "declared", False):
            s += "d"
        parts.append(s)
    return " & ".join(parts) if parts else "did not bat"


def _build_tournament_sim_match(tourney, t1, t2, pitch, weather, match_id, manager_id):
    """Build the headless match object for `cvt sim` / `cvt simall`.

    A Test tournament stores format_overs 90, which is a day's play - not a 90-over
    innings. Handing that straight to CricketMatch is what made a simmed Test come out
    as a single 90-over slog, so branch on it here exactly like start_match does and
    build the Test engine's match instead. Returns (match, runner) where runner is the
    synchronous simulator to hand to asyncio.to_thread.
    """
    fmt = tourney.get("format_overs", 20)
    t_bat, t_bowl = (t1, t2) if random.random() < 0.5 else (t2, t1)
    if fmt == 90:
        match = TestMatchObj(t_bat, t_bowl, pitch, weather, pink_ball=False)
        match.is_player_test = False
        runner = _run_full_test_sync
    else:
        match = CricketMatch(None, None, 0, 0, t1, t2, fmt, pitch, weather)
        match.innings1 = InningsState(t_bat, t_bowl)
        runner = _run_full_match_sync
    match.tournament_server_id = tourney["server_id"]
    match.tournament_match_id = match_id
    match.tournament_type = tourney.get("tournament_type", "round_robin")
    match.manager_id = manager_id
    match.tournament_name = tourney["name"]
    match.sim_only = True
    match._scorecard_players = None
    return match, runner


def _sim_super_over(match: CricketMatch):
    """Headless: break a tie via simulated super over(s); sets match.tiebreak_winner_name.
    Team that batted 2nd bats first; max 2 wickets / 6 balls; replays (swapping order) if tied again."""
    bat_team = _live_team(match, match.innings2.batting_team)   # batted 2nd in the main match -> bats first in the SO
    bowl_team = _live_team(match, match.innings1.batting_team)
    for _ in range(25):  # safety cap against pathological repeated ties
        so = CricketMatch(match.p1, match.p2, match.p1_id, match.p2_id,
                          match.team1, match.team2, format_overs=1,
                          pitch=match.pitch, weather=match.weather)
        so.is_super_over = True
        so.sim_only = True
        so.simulation_mode = "whole_match"   # auto-promote the next batter on a wicket
        so.max_balls = 6

        def _so_innings(inn, chasing):
            so.current_innings = inn
            attempts = 0
            while inn.wickets < 2 and inn.total_balls < 6 and attempts < 120:
                attempts += 1  # hard cap guards against a pathological run of wides/no-balls
                if chasing and inn.total_runs >= so.target:
                    break
                if inn.total_balls % 6 == 0 and not inn.over_log:
                    b = get_smart_ai_bowler(inn, so.pitch, so.weather, so.format_overs)
                    if b:
                        inn.current_bowler = b
                execute_ball_math(so)

        so.innings1 = InningsState(bat_team, bowl_team)
        so.current_innings_num = 1
        _so_innings(so.innings1, False)
        so.target = so.innings1.total_runs + 1
        so.innings2 = InningsState(bowl_team, bat_team)
        so.current_innings_num = 2
        _so_innings(so.innings2, True)

        r1, r2 = so.innings1.total_runs, so.innings2.total_runs
        if r1 != r2:
            match.tiebreak_winner_name = bat_team["name"] if r1 > r2 else bowl_team["name"]
            return
        bat_team, bowl_team = bowl_team, bat_team  # still tied - swap who bats first and replay
