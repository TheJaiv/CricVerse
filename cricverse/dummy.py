"""Owner data-farm runs."""
import discord
import time
from engine.test_simulation import TestMatch as TestMatchObj, simulate_match as _test_sim_match
from cricverse.models.match import CricketMatch, InningsState
from cricverse.sim import _run_full_match_sync



# ---- Dummy data-farm run (owner-only `cv dummyrun`) ----
# Balanced XIs drafted from the live player DB (league/dummy_run.py), played headless
# across every pitch x weather combo ONLY to grow global_stats (GS) + conditions_stats
# (PW). No tournament doc, no scorecard persistence - the two recorders fire and the
# match is discarded, which is what keeps it quick. T20/ODI go through
# _simulate_dummy_match, Tests through _simulate_dummy_test_match; each format keeps its
# own conditions counter so a mixed run still covers every cell in every format.
_DUMMY_RUN = {"active": False}   # live progress; see PrefixCog.dummyrun
_DUMMY_TEAM_NAMES = [
    "Falcons", "Titans", "Rangers", "Vipers", "Chargers", "Nomads", "Sentinels",
    "Cyclones", "Mavericks", "Wolves", "Corsairs", "Phantoms", "Outlaws", "Kestrels",
    "Raptors", "Blazers",
]

def _simulate_dummy_match(a_players, b_players, pitch, weather, idx, rng, format_overs=20):
    """Play one headless limited-overs match (20 or 50 overs) between two pre-drafted
    balanced XIs and return the finished match. Stats are deferred (_defer_stats) so the
    caller records them - per match in slow mode, or accumulated for a bulk write in fast."""
    n = _DUMMY_TEAM_NAMES
    t1 = {"name": n[(idx * 2) % len(n)], "players": a_players, "subs": []}
    t2 = {"name": n[(idx * 2 + 1) % len(n)], "players": b_players, "subs": []}
    match = CricketMatch(t1["name"], t2["name"], 1, 2, t1, t2,
                         format_overs=format_overs, pitch=pitch, weather=weather)
    match.sim_only = True
    match.verbose = False
    match.simulation_mode = "whole_match"
    match._defer_stats = True   # caller owns recording (batched); skip the inline recorders
    # Coin toss: randomise who bats first so home/away and bat/chase data stays unbiased.
    if rng.random() < 0.5:
        match.batting_first_id, match.bowling_first_id = 1, 2
        bat, bowl = t1, t2
    else:
        match.batting_first_id, match.bowling_first_id = 2, 1
        bat, bowl = t2, t1
    match.innings1 = InningsState(bat, bowl)
    match.current_innings = match.innings1
    _run_full_match_sync(match)
    return match


def _simulate_dummy_test_match(a_players, b_players, pitch, weather, idx, rng):
    """Play one headless 5-day Test between two pre-drafted balanced XIs and return the
    finished match. No _defer_stats flag here - the Test engine never records anything
    itself (the live path records in _test_finish_match), so the caller already owns it.
    Red ball only: a pink-ball day-night Test plays differently but would land in the
    same pitch x weather cell, so mixing them in would muddy the conditions tracker."""
    n = _DUMMY_TEAM_NAMES
    t1 = {"name": n[(idx * 2) % len(n)], "players": a_players}
    t2 = {"name": n[(idx * 2 + 1) % len(n)], "players": b_players}
    # Coin toss: randomise who bats first so the bat/bowl-first split stays unbiased.
    bat, bowl = (t1, t2) if rng.random() < 0.5 else (t2, t1)
    match = TestMatchObj(bat, bowl, pitch, weather, pink_ball=False)
    match.is_player_test = False
    _test_sim_match(match)
    return match


def _dummy_embed(state, error=None):
    """Live progress / final summary for a dummy run, built from _DUMMY_RUN."""
    d = _DUMMY_RUN
    done, total = d.get("done", 0), d.get("total", 0)
    pct = (done / total) if total else 0
    elapsed = max(time.time() - d.get("started", time.time()), 1e-6)
    rate = done / elapsed
    featured, pool, db = len(d.get("featured", ())), d.get("pool", 0), d.get("db", 0)
    combos, cposs = len(d.get("combos", ())), d.get("combos_possible", 0)
    colour = {"running": discord.Color.blurple(), "done": discord.Color.green(),
              "cancelled": discord.Color.orange(), "error": discord.Color.red()}.get(state, discord.Color.blurple())
    title = {"running": "⚙️ Dummy run — in progress", "done": "✅ Dummy run — complete",
             "cancelled": "🛑 Dummy run — cancelled", "error": "❌ Dummy run — error"}.get(state, "Dummy run")
    filled = int(pct * 20)
    bar = "█" * filled + "░" * (20 - filled)
    e = discord.Embed(title=title, color=colour)
    e.add_field(name="Matches", value=f"`{bar}`\n**{done:,}/{total:,}**  ({pct:.0%})", inline=False)
    e.add_field(name="Players featured", value=f"**{featured:,}** / {pool:,} pool\n-# {db:,} in DB", inline=True)
    e.add_field(name="Conditions", value=f"**{combos}** / {cposs} cells\n-# pitch×weather×format", inline=True)
    e.add_field(name="Speed", value=f"**{rate:.0f}**/s · {elapsed:.0f}s\n-# {d.get('fmt_label', 'T20')} · {d.get('mode', 'fast')}", inline=True)
    if state == "running":
        remaining = (total - done) / rate if rate > 0 else 0
        e.set_footer(text=f"~{remaining:.0f}s left · cv dummyrun stop to cancel")
    elif state == "error":
        e.set_footer(text=f"{type(error).__name__}: {error}"[:200])
    else:
        e.set_footer(text="Fed into global stats + the conditions tracker · nothing saved to the tournament DB")
    return e
