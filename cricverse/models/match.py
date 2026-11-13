"""Test-player XIs, batter/bowler/innings state, CricketMatch and ClubMatch."""
import discord
import random
from core.subscription_manager import get_all_players

# ---- Core data structures & fallbacks ----

# Hardcoded fallback database to prevent crashes if the CSV is empty
# Default teams: two COMPLETELY EQUAL sides (stat-for-stat mirror images).
# Identical bat/bowl/role/archetype at every position, only the names differ, so
# a default-vs-default match is a true 50/50 contest. Balanced XI: 5 batters
# (incl. WK), 2 all-rounders, 4 bowlers, with a pace + spin mix for all pitches.
# Primary skill ratings span 80-92 (solid pros up to a marquee 92 star). Bowlers
# keep a realistic lower-order bat, batters a token bowl - the 80-92 range is the
# headline (primary) skill of each player. Both XIs share these exact stats.
_EQUAL_TEMPLATE = [
    # (bat, bowl, archetype, role)
    (88, 12, "Aggressor", "Batter"),               # opener
    (84, 12, "Anchor",    "Batter"),               # opener
    (92, 15, "Anchor",    "Batter"),               # marquee No.3
    (86, 18, "Aggressor", "Batter"),               # No.4
    (85, 10, "Finisher",  "Batter_WK"),            # keeper
    (82, 85, "Finisher",  "All-Rounder_Pace"),     # pace all-rounder
    (80, 86, "Anchor",    "All-Rounder_Spin_Off"), # spin all-rounder
    (42, 88, "Aggressor", "Bowler_Pace"),          # frontline pace
    (35, 90, "Finisher",  "Bowler_Pace"),          # spearhead pace
    (38, 80, "Standard",  "Bowler_Pace"),          # third seamer (range floor)
    (30, 86, "Standard",  "Bowler_Spin_Leg"),      # leg-spinner
]
_PROTAGONIST_NAMES = [
    "David Warner", "Usman Khawaja", "Virat Kohli", "Travis Head", "Jos Buttler",
    "Ben Stokes", "Ravichandran Ashwin", "Mitchell Starc", "Jasprit Bumrah",
    "Josh Hazlewood", "Rashid Khan",
]
_RIVAL_NAMES = [
    "Rohit Sharma", "Dimuth Karunaratne", "Joe Root", "Suryakumar Yadav", "Quinton de Kock",
    "Hardik Pandya", "Mohammad Nabi", "Kagiso Rabada", "Trent Boult",
    "Mohammed Shami", "Yuzvendra Chahal",
]
def _build_equal_xi(names):
    return [
        {"name": n, "bat": b, "bowl": bo, "archetype": a, "role": r}
        for n, (b, bo, a, r) in zip(names, _EQUAL_TEMPLATE)
    ]
TEAMS_DATA = {
    "Team 1": {"name": "The Protagonists", "players": _build_equal_xi(_PROTAGONIST_NAMES)},
    "Team 2": {"name": "The Rivals",       "players": _build_equal_xi(_RIVAL_NAMES)},
}


def _db_rated(players):
    """Refresh a built-in / hardcoded roster (the 'default' + vs-AI XI and its impact
    subs) with LIVE database ratings by name, so these players enter matches - and
    global stats - with their real DB bat/bowl/role/archetype, not the equal-XI
    template baked in at import. Names absent from the DB keep their template entry.
    Always returns fresh dicts (mirrors _saved_team_lineup; done at use-time because
    the DB isn't loaded yet when TEAMS_DATA is built at import)."""
    try:
        dbmap = {p["name"].lower(): p for p in get_all_players()}
    except Exception:
        dbmap = {}
    return [dict(dbmap.get(p["name"].lower(), p)) for p in players]


# Player-test helpers (cv testplayer) - build two balanced XIs whose OVR is scaled
#    relative to the tested players, so a single player can be watched in a fair (or
#    deliberately easy/hard) context. The balanced template above is recentred to a
# target OVR; role structure + internal spread are preserved.
_TEST_WK_SLOT = (85, 10, "Finisher", "Batter_WK")

def _clamp_rt(x):
    return max(20, min(99, int(round(x))))

def _scaled_xi_from_template(slots, name_prefix, start_idx, target_ovr):
    """Build filler/opponent players from balanced template `slots`, recentred so the
    XI's average OVR ≈ target_ovr (primary skill shifted fully, secondary half)."""
    base = [_player_overall({"bat": b, "bowl": bo, "role": r}) for (b, bo, a, r) in _EQUAL_TEMPLATE]
    delta = target_ovr - (sum(base) / len(base))
    out = []
    for j, (b, bo, a, r) in enumerate(slots):
        if r.startswith("All-Rounder"):
            nb, nbo = b + delta, bo + delta
        elif r.startswith("Bowler"):
            nb, nbo = b + delta * 0.5, bo + delta
        else:
            nb, nbo = b + delta, bo + delta * 0.5
        out.append({"name": f"{name_prefix} {start_idx + j + 1}", "bat": _clamp_rt(nb),
                    "bowl": _clamp_rt(nbo), "archetype": a, "role": r})
    return out

def build_test_home_xi(tested, target_ovr, prefix="Home Net"):
    """Tested players (their REAL ratings) + balanced fillers scaled to target_ovr,
    completing a legal XI (keeper guaranteed)."""
    core = [dict(p) for p in tested][:11]
    need = 11 - len(core)
    slots = [_EQUAL_TEMPLATE[(len(core) + i) % len(_EQUAL_TEMPLATE)] for i in range(need)]
    fillers = _scaled_xi_from_template(slots, prefix, len(core), target_ovr) if need else []
    xi = core + fillers
    if not _has_wk(xi):
        wk = _scaled_xi_from_template([_TEST_WK_SLOT], prefix, 0, target_ovr)[0]
        wk["name"] = f"{prefix} Keeper"
        if fillers:
            xi[-1] = wk
        elif len(xi) < 11:
            xi.append(wk)
        else:
            # full tested XI, no keeper - hand the gloves to the best pure batter
            cand = max((p for p in xi if (p.get("role") or "").startswith("Batter")),
                       key=lambda p: p.get("bat", 0), default=None)
            if cand:
                cand["role"] = "Batter_WK"
    return xi[:11]

def build_test_away_xi(target_ovr):
    """A full balanced opposition XI recentred to target_ovr."""
    return _scaled_xi_from_template(list(_EQUAL_TEMPLATE), "Net", 0, target_ovr)

# difficulty -> OVR offset applied to every non-tested player, relative to the tested avg
_TEST_DIFFICULTY = {"weak": -8, "balanced": 0, "tough": +8}


def _apply_order_pins(xi, pins):
    """Re-seat pinned players ("Virat Kohli 3" -> position 3) inside an engine-ordered
    XI. Unpinned players keep their engine order around the pins. `pins` maps player
    name -> 1-based position; names not in this XI are ignored (split mode)."""
    mine = {n: pos for n, pos in pins.items() if any(p["name"] == n for p in xi)}
    if not mine:
        return xi
    rest = [p for p in xi if p["name"] not in mine]
    out = rest
    for name, pos in sorted(mine.items(), key=lambda kv: kv[1]):
        player = next(p for p in xi if p["name"] == name)
        out.insert(min(max(pos - 1, 0), len(out)), player)
    return out


class _TestDifficultyView(discord.ui.View):
    """Weak / Balanced / Tough picker for cv testplayer. Sets .value then stops."""
    def __init__(self, owner_id):
        super().__init__(timeout=90)
        self.owner_id = owner_id
        self.value = None

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message("❌ Only the tester can choose.", ephemeral=True)
            return False
        return True

    async def _pick(self, interaction, value, label):
        self.value = value
        await interaction.response.edit_message(content=f"⚔️ Opposition strength: **{label}**", view=None)
        self.stop()

    @discord.ui.button(label="Weak", style=discord.ButtonStyle.success, emoji="🟢")
    async def btn_weak(self, interaction, button):
        await self._pick(interaction, "weak", "Weak (lower OVR)")

    @discord.ui.button(label="Balanced", style=discord.ButtonStyle.primary, emoji="🟡")
    async def btn_balanced(self, interaction, button):
        await self._pick(interaction, "balanced", "Balanced (same OVR)")

    @discord.ui.button(label="Tough", style=discord.ButtonStyle.danger, emoji="🔴")
    async def btn_tough(self, interaction, button):
        await self._pick(interaction, "tough", "Tough (higher OVR)")


class _TestFormatView(discord.ui.View):
    """T20 / ODI picker for cv testplayer. Sets .value (overs) then stops."""
    def __init__(self, owner_id):
        super().__init__(timeout=90)
        self.owner_id = owner_id
        self.value = None

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message("❌ Only the tester can choose.", ephemeral=True)
            return False
        return True

    async def _pick(self, interaction, overs, label):
        self.value = overs
        await interaction.response.edit_message(content=f"🏏 Format: **{label}**", view=None)
        self.stop()

    @discord.ui.button(label="T20 (20 overs)", style=discord.ButtonStyle.primary)
    async def btn_t20(self, interaction, button):
        await self._pick(interaction, 20, "T20")

    @discord.ui.button(label="ODI (50 overs)", style=discord.ButtonStyle.secondary)
    async def btn_odi(self, interaction, button):
        await self._pick(interaction, 50, "ODI")

class BatterStats:
    def __init__(self, profile):
        self.profile = profile
        self.runs_scored = 0
        self.balls_faced = 0
        self.dismissal = "not out"
        self.fours = 0
        self.sixes = 0
        self.form_factor = random.uniform(0.96, 1.04) # Smoothed out to prevent massive RNG blowouts

class BowlerStats:
    def __init__(self, profile):
        self.profile = profile
        self.runs_conceded = 0
        self.balls_bowled = 0
        self.wickets_taken = 0
        self.form_factor = random.uniform(0.96, 1.04)

class InningsState:
    def __init__(self, batting_team, bowling_team):
        self.batting_team = batting_team
        self.bowling_team = bowling_team
        self.total_runs = 0
        self.wickets = 0
        self.total_balls = 0
        self.over_log = []
        self.partnership_runs = 0
        self.extras = 0
        self.last_ball_boundary = False
        
        self.current_striker_idx = 0
        self.current_non_striker_idx = 1
        self.next_batter_idx = 2
        self.current_bowler = None
        
        self.batting_stats = {p["name"]: BatterStats(p) for p in batting_team["players"]}
        self.bowling_stats = {p["name"]: BowlerStats(p) for p in bowling_team["players"]}

class CricketMatch:
    def __init__(self, p1, p2, p1_id, p2_id, team1, team2, format_overs=20, pitch="Flat", weather="Clear"):
        self.p1 = p1
        self.p2 = p2
        self.p1_id = p1_id
        self.p2_id = p2_id
        self.team1 = team1
        self.team2 = team2
        self.t1_subs = team1.get("subs", [])
        self.t2_subs = team2.get("subs", [])
        self.t1_impact_used = False
        self.t2_impact_used = False
        self.format_overs = format_overs
        self.max_balls = format_overs * 6
        self.pitch = pitch
        self.weather = weather
        
        self.is_ai_game = (p2_id is None)
        self.toss_winner = None
        self.batting_first_id = None
        self.bowling_first_id = None
        
        self.innings1 = None
        self.innings2 = None
        self.current_innings_num = 1
        self.current_innings = None
        
        self.simulation_mode = "interactive"
        self.current_delivery_selection = None
        self.current_shot_selection = None
        self.temp_variation = None
        self.last_commentary = "Match is initializing..."
        self.impact_player = False   # T20 impact player rule flag
        self._pending_bowler = None  # bowler selected before over hub, applied when over starts

    def get_striker_user_id(self):
        if self.current_innings_num == 1:
            return self.batting_first_id
        return self.bowling_first_id

    def get_bowler_user_id(self):
        if self.current_innings_num == 1:
            return self.bowling_first_id
        return self.batting_first_id


def _match_max_wickets(match):
    """Wickets that end an innings. Default 10 (full XI); super-overs use 2; club
    matches set `max_wickets` = squad size so the last batter bats alone, then it's all out."""
    if getattr(match, 'is_super_over', False):
        return 2
    return getattr(match, 'max_wickets', 10)


class ClubMatch(CricketMatch):
    """Career club match: per-player turn control. `get_striker_user_id` /
    `get_bowler_user_id` resolve to the OWNER of the player currently batting / bowling
    (so each player clicks their own action), while the captains drive the SELECTION
    steps (openers, next batter, bowler) via the *_captain_id helpers."""
    def get_striker_user_id(self):
        inn = self.current_innings
        try:
            owner = inn.batting_team["players"][inn.current_striker_idx].get("owner_id")
            if owner is not None:
                return owner
        except Exception:
            pass
        return super().get_striker_user_id()

    def get_bowler_user_id(self):
        inn = self.current_innings
        try:
            if inn and inn.current_bowler and inn.current_bowler.get("owner_id") is not None:
                return inn.current_bowler["owner_id"]
        except Exception:
            pass
        return super().get_bowler_user_id()

    def _cap_of(self, team):
        return getattr(self, "_caps", {}).get(team["name"]) if team else None

    def batting_captain_id(self):
        return self._cap_of(self.current_innings.batting_team) if self.current_innings else None

    def bowling_captain_id(self):
        return self._cap_of(self.current_innings.bowling_team) if self.current_innings else None


def _is_bot_uid(uid):
    """Club bots use negative pseudo-ids so no real Discord user can act for them."""
    return uid is not None and uid < 0

def _striker_is_bot(match):
    try:
        inn = match.current_innings
        return bool(inn.batting_team["players"][inn.current_striker_idx].get("is_bot"))
    except Exception:
        return False

def _bowler_is_bot(match):
    try:
        return bool(match.current_innings.current_bowler.get("is_bot"))
    except Exception:
        return False

def _is_career_match(match):
    """Career-mode match (club / debut / scenario) - fully interactive, no Auto-Ball / Sim."""
    return bool(getattr(match, "is_club", False) or getattr(match, "is_debut", False)
                or getattr(match, "is_scenario", False))


def _bind_later_names():
    """Called by cricverse/__init__.py once every module has loaded: these
    names are defined in modules later in the load order."""
    global _has_wk, _player_overall
    from cricverse.views.setup import _has_wk
    from cricverse.players import _player_overall
