"""Step-by-step match setup."""
import discord
import random
import re
import difflib
import asyncio
from league.rating_league import apply_tournament_boosts
from core.subscription_manager import (
    consume_quota, get_all_players, apply_server_overrides, list_custom_teams,
)
from core.owners import ADMIN_DISCORD_ID
from cricverse.state import active_games, active_setups, bot, setup_states
from cricverse.models.match import CricketMatch, InningsState
from cricverse.match.flow import loop_entire_match_simulation
from cricverse.views.over_hub import prompt_bowler_then_hub
from cricverse.career_matches import prompt_club_openers



# ---- New step-by-step match setup flow ----


class MatchSetupState:
    def __init__(self, p1, p2, p1_id, p2_id):
        self.p1 = p1
        self.p2 = p2
        self.p1_id = p1_id
        self.p2_id = p2_id
        self.format_overs = 20
        self.impact_player = False
        self.t1_name = "Team 1"
        self.t1_roster = []
        self.t1_squad = []
        self.t1_captain = None
        self.t2_name = "Team 2"
        self.t2_roster = []
        self.t2_squad = []
        self.t2_captain = None
        self.pitch = "Flat"
        self.weather = "Clear"
        # The toss now runs BEFORE the XIs are entered, so its result lives on the
        # setup state until the match object is built. winner None = AI opponent.
        self.toss_winner_id = None
        self.toss_choice = None      # "Bat" / "Bowl"
        self.tournament_name = "TOURNAMENT"
        self.home_team_id = p1_id
        self.sim_only = False
        # Player-test matches are a sandbox for evaluating players. They must not
        # consume a subscriber's daily allowance or advance the public match totals.
        self.is_player_test = False


# Captain & Wicket-Keeper rules (enforced at the start of every match setup)
# Every XI must carry a keeper, and exactly one player is captain (+1 to their main
# skill). A line in a typed XI may end with '(C)' to name the captain inline; '(c)'
# and '(captain)' are accepted too, though '(C)' is the documented form.
_CAPTAIN_MARK_RE = re.compile(r"\s*\(\s*(c|captain)\s*\)\s*$", re.IGNORECASE)


def _strip_captain_mark(line):
    """(clean_line, marked, lowercase_c_used) - pull a trailing captain marker off a
    typed player line. lowercase_c_used flags the '(c)' form so we can nudge towards
    the documented '(C)'."""
    m = _CAPTAIN_MARK_RE.search(line)
    if not m:
        return line, False, False
    return line[:m.start()].rstrip(), True, (m.group(1) == "c")


# 'L' = a reluctant bowler: the AI should avoid giving them overs unless the frontline
# attack runs out of quota. Written as a trailing '(L)' or a bare trailing ' L'.
_NOBOWL_MARK_RE = re.compile(r"\s*(?:\(\s*l\s*\)|\s+l)\s*$", re.IGNORECASE)


def _strip_nobowl_mark(line):
    """(clean_line, marked) - pull a trailing 'don't bowl him' marker off a typed line."""
    m = _NOBOWL_MARK_RE.search(line)
    if not m:
        return line, False
    return line[:m.start()].rstrip(), True


def _has_wk(players):
    """True if the XI contains at least one wicket-keeper (any 'WK' role)."""
    return any("WK" in (p.get("role") or "") for p in players)


def _captain_skill_field(p):
    """Which skill a captain's +1 lands on: a batter's bat, a bowler's bowl, an
    all-rounder's STRONGER suit (bat==bowl -> random) so we never boost a weak suit."""
    role = p.get("role") or ""
    bat, bowl = int(p.get("bat", 0)), int(p.get("bowl", 0))
    if "All-Rounder" in role:
        if bat > bowl: return "bat"
        if bowl > bat: return "bowl"
        return random.choice(["bat", "bowl"])
    if "Bowler" in role:
        return "bowl"
    return "bat"          # Batter / Batter_WK


def _player_strength(p):
    """A player's headline rating (their best suit) - used to auto-pick a captain."""
    role = p.get("role") or ""
    bat, bowl = int(p.get("bat", 0)), int(p.get("bowl", 0))
    if "All-Rounder" in role: return max(bat, bowl)
    if "Bowler" in role: return bowl
    return bat


def apply_captain_boost(players, captain_name):
    """Return a NEW list with the named captain's primary skill +1 (capped 99) and an
    is_captain flag. The captain dict is COPIED so the shared global DB dict is never
    mutated (rosters often hold the same object the player DB does)."""
    if not captain_name:
        return players
    out, done = [], False
    for p in players:
        if not done and p.get("name") == captain_name and not p.get("is_captain"):
            fld = _captain_skill_field(p)
            out.append({**p, fld: min(99, int(p.get(fld, 0)) + 1),
                        "is_captain": True, "captain_skill": fld})
            done = True
        else:
            out.append(p)
    return out


def with_captain(players):
    """Guarantee a team has exactly one captain at match-build time: honor a captain
    chosen during setup (is_captain already set), otherwise auto-pick the strongest
    player. Keeps AI / sim-only / default sides on a level footing with chosen XIs."""
    if not players or any(p.get("is_captain") for p in players):
        return players
    return apply_captain_boost(players, max(players, key=_player_strength).get("name"))


def captain_note(players):
    """One-line summary of who the captain is and where their boost went, for setup msgs."""
    cap = next((p for p in players if p.get("is_captain")), None)
    if not cap:
        return ""
    skill = "Batting" if cap.get("captain_skill") == "bat" else "Bowling"
    return f"🧢 **Captain:** {cap['name']}  ·  Boost to {skill}"


def parse_pasted_roster(raw_text, db_players, max_lines=16):
    """Resolve typed names -> player dicts. A player line may end with a captain marker
    ('(C)' documented; '(c)'/'(captain)' also accepted) to name the captain inline and
    skip the captain prompt. `max_lines` caps how many lines are read (16 = 11 XI + 5
    impact; pass more for a squad). Returns
    (found_players, missing_names, captain_name, captain_error, lowercase_mark_used)."""
    # Create a lookup map where keys are lowercase for easy matching
    db_map = {p["name"].lower(): p for p in db_players}
    db_names_list = list(db_map.keys())

    found_players = []
    missing_names = []
    seen_names = set() # NEW: Tracks who is already in the XI
    captain_name = None
    captain_marks = 0
    lowercase_mark_used = False

    lines = [l.strip() for l in raw_text.split("\n") if l.strip()]
    for line in lines[:max_lines]:
        # Strip the no-bowl 'L' on both sides of the captain mark so "X (C) L" and
        # "X L (C)" both work.
        core, _nb1 = _strip_nobowl_mark(line)
        core, marked, low = _strip_captain_mark(core)
        core, _nb2 = _strip_nobowl_mark(core)
        nobowl = _nb1 or _nb2
        if marked:
            captain_marks += 1
            lowercase_mark_used = lowercase_mark_used or low
        query = core.lower()
        matched_player = None

        # 1. Exact match
        if query in db_map:
            matched_player = db_map[query]
        # 2. Fuzzy match
        else:
            matches = difflib.get_close_matches(query, db_names_list, n=1, cutoff=0.6)
            if matches:
                matched_player = db_map[matches[0]]
            else:
                missing_names.append(core)

        # 3. Duplicate check before adding to the team
        if matched_player:
            if nobowl:
                # Copy first - the matched dict is the shared DB object.
                matched_player = dict(matched_player)
                matched_player["avoid_bowl"] = True
            if matched_player["name"] not in seen_names:
                found_players.append(matched_player)
                seen_names.add(matched_player["name"])
                if marked and captain_name is None:
                    captain_name = matched_player["name"]
            else:
                # If they try to add a duplicate, flag it as an error!
                missing_names.append(f"{core} (Duplicate Entry)")

    # More than one '(C)' is ambiguous -> invalid (the caller re-prompts).
    captain_error = "multiple" if captain_marks > 1 else None
    return found_players, missing_names, captain_name, captain_error, lowercase_mark_used

def format_xi_display(players):
    lines = []
    for i, p in enumerate(players, 1):
        role_short = p["role"].replace("All-Rounder", "AR").replace("Bowler", "BWL").replace("Batter", "BAT").replace("_", " ")
        mark = " · 🚫 no-bowl (L)" if p.get("avoid_bowl") else ""
        lines.append(f"`{i:>2}.` **{p['name']}** — {role_short}{mark}")
    return "\n".join(lines)


def _saved_team_lineup(ct):
    """Resolve a saved team's stored names back to live DB dicts, re-applying the
    persisted no-bowl 'L' flags (flagged players are COPIED so the shared DB dicts
    are never mutated). Returns (players, impact, missing_xi, missing_impact)."""
    dbmap = {p["name"].lower(): p for p in get_all_players()}
    nobowl = {n.lower() for n in ct.get("nobowl", [])}

    def _take(names, cap):
        out = []
        for nm in names:
            p = dbmap.get(nm.lower())
            if p:
                out.append({**p, "avoid_bowl": True} if nm.lower() in nobowl else p)
        return out[:cap]

    players = _take(ct.get("players", []), 11)
    impact = _take(ct.get("impact", []), 5)
    missing_xi = [nm for nm in ct.get("players", []) if nm.lower() not in dbmap]
    missing_impact = [nm for nm in ct.get("impact", []) if nm.lower() not in dbmap]
    return players, impact, missing_xi, missing_impact


# Step 1: Format & Impact Player
# Step 1: Format & Impact Player

def _setup_cancelled_check(view):
    """Fail-open guard for pre-match setup views: only blocks if endmatch explicitly
    marked this setup cancelled. Leaves tournament/other flows (no flag) untouched."""
    async def interaction_check(interaction: discord.Interaction) -> bool:
        if getattr(getattr(view, "state", None), "cancelled", False):
            try:
                await interaction.response.send_message(
                    "🛑 This setup was ended. Start again with `cv match`.", ephemeral=True)
            except Exception:
                pass
            return False
        return True
    return interaction_check

class FormatSelectView(discord.ui.View):
    def __init__(self, state: MatchSetupState, channel):
        super().__init__(timeout=120)
        self.state = state
        self.channel = channel
    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return await _setup_cancelled_check(self)(interaction)

    @discord.ui.select(placeholder="Select Match Format...", options=[
        discord.SelectOption(label="T20 (20 Overs)", value="20", emoji="⚡"),
        discord.SelectOption(label="ODI (50 Overs)", value="50", emoji="🏆"),
        discord.SelectOption(label="TEST (5 Days · 4 Innings)", value="90", emoji="🎩"),
        discord.SelectOption(label="Custom Format", value="custom", emoji="⚙️")
    ])
    async def select_format(self, interaction: discord.Interaction, select: discord.ui.Select):
        if interaction.user.id != self.state.p1_id and interaction.user.id != getattr(self.state, "manager_id", None):
            return await interaction.response.send_message("Only Host or Manager.", ephemeral=True)

        val = select.values[0]
        if val == "custom":
            await interaction.response.send_modal(CustomOversModal(self.state, self.channel))
        else:
            await interaction.response.defer()

            # Player tests are deliberately quota-free; all other setup flows still
            # reserve their daily allowance once a format has been selected.
            if not getattr(self.state, "is_player_test", False):
                allowed, reason = await asyncio.to_thread(consume_quota, str(interaction.user.id), str(interaction.guild.id) if interaction.guild else None, val, str(ADMIN_DISCORD_ID))
                if not allowed:
                    return await interaction.followup.send(reason, ephemeral=True)

            self.state.format_overs = int(val)
            if val == "20":
                await interaction.edit_original_response(content=f"✅ Format set: **T20 (20 overs)**\n\n🌟 <@{self.state.p1_id}> — Enable **Impact Player** rule?", view=ImpactPlayerView(self.state, self.channel))
            else:
                label = {"50": "ODI (50 overs)", "90": "Test (5 Days · 4 Innings)"}.get(val, f"{val} overs")
                await interaction.edit_original_response(content=f"✅ Format set: **{label}**", view=None)
                if getattr(self.state, "tournament_server_id", None):
                    await proceed_to_conditions(self.channel, self.state)
                else:
                    await ask_team1_name(self.channel, self.state)

class CustomOversModal(discord.ui.Modal, title="Custom Over Count"):
    overs_input = discord.ui.TextInput(label="Number of Overs (1-90)", max_length=2, required=True)
    def __init__(self, state: MatchSetupState, channel):
        super().__init__()
        self.state = state
        self.channel = channel
    async def on_submit(self, interaction: discord.Interaction):
        try:
            val = int(self.overs_input.value)
            if not (1 <= val <= 90): raise ValueError
        except: return await interaction.response.send_message("❌ Enter a number between 1 and 90.", ephemeral=True)
        
    
        await interaction.response.defer()
        if not getattr(self.state, "is_player_test", False):
            allowed, reason = await asyncio.to_thread(consume_quota, str(interaction.user.id), str(interaction.guild.id) if interaction.guild else None, "custom", str(ADMIN_DISCORD_ID))
            if not allowed:
                return await interaction.followup.send(reason, ephemeral=True)

        self.state.format_overs = val
        # FIX: Atomic edit prevents the crash
    
        await interaction.edit_original_response(content=f"✅ Format set: **Custom ({val} overs)**", view=None)
        if getattr(self.state, "tournament_server_id", None):
            await proceed_to_conditions(self.channel, self.state)
        else:
            await ask_team1_name(self.channel, self.state)

class ImpactPlayerView(discord.ui.View):
    def __init__(self, state, channel):
        super().__init__()
        self.state = state
        self.channel = channel
    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return await _setup_cancelled_check(self)(interaction)
    @discord.ui.button(label="Yes (Impact Player)", style=discord.ButtonStyle.success)
    async def btn_yes(self, interaction, button):
        if interaction.user.id != self.state.p1_id and interaction.user.id != getattr(self.state, "manager_id", None): return
        self.state.impact_player = True
        
        await interaction.response.edit_message(content="✅ **Impact Player rule enabled!**", view=None)
        if getattr(self.state, "tournament_server_id", None): await proceed_to_conditions(self.channel, self.state)
        else: await ask_team1_name(self.channel, self.state)
    @discord.ui.button(label="No (Standard 11)", style=discord.ButtonStyle.secondary)
    async def btn_no(self, interaction, button):
        if interaction.user.id != self.state.p1_id and interaction.user.id != getattr(self.state, "manager_id", None): return
        self.state.impact_player = False
        # FIX: Atomic edit
        await interaction.response.edit_message(content="✅ Standard rules applied.", view=None)
        if getattr(self.state, "tournament_server_id", None): await proceed_to_conditions(self.channel, self.state)
        else: await ask_team1_name(self.channel, self.state)

# Step 2: Chat-Based Team Name / XI Prompts
# (Setup order: names -> pitch & weather -> toss -> XIs, so captains can shape
#  their 11 around the toss result and conditions.)

async def ask_team1_name(channel, state):
    await channel.send(f"🏏 <@{state.p1_id}> — Type your **team name** (e.g. `India`):\n*(Reply directly in this channel)*")
    active_setups[channel.id] = ("awaiting_team1_name", state)

def _saved_teams_hint(channel):
    """A one-line hint about loading saved custom teams at the XI step (no name list - the
    global pool can be large, so we just point to `cv teams` to browse)."""
    if not list_custom_teams():
        return "\n-# 💡 Tip: save a lineup with `cv saveteam \"<name>\"`, then just type its name here to load it."
    return "\n-# 💡 Or type a **saved team** name to load it instantly  ·  browse them with `cv teams`."

async def ask_team1_xi(channel, state):
    if state.impact_player:
        await channel.send(f"📋 <@{state.p1_id}> — Type your **Playing XI + up to 5 Subs** (one per line, 11-16 total) OR type `default`:\n```text\nPlayer 1\n...\nPlayer 11\nSub 1\n...```" + _saved_teams_hint(channel))
    else:
        await channel.send(f"📋 <@{state.p1_id}> — Type your **Playing XI** (one per line) OR type `default` for a built-in team:\n```text\nVirat Kohli\nRohit Sharma\n...```" + _saved_teams_hint(channel))
    active_setups[channel.id] = ("awaiting_team1_xi", state)

async def ask_team2_name(channel, state):
    target_id = state.p2_id if state.p2_id else state.p1_id
    await channel.send(f"🏏 <@{target_id}> — Type **Team 2's name**:\n*(Reply directly in this channel)*")
    active_setups[channel.id] = ("awaiting_team2_name", state)

async def ask_team2_xi(channel, state):
    target_id = state.p2_id if state.p2_id else state.p1_id
    if state.impact_player:
        await channel.send(f"📋 <@{target_id}> — Type **Team 2's Playing XI + up to 5 Subs** (one per line, 11-16 total) OR type `default`:\n```text\nPlayer 1\n...\nPlayer 11\nSub 1\n...```" + _saved_teams_hint(channel))
    else:
        await channel.send(f"📋 <@{target_id}> — Type **Team 2's Playing XI** (one per line) OR type `default` for a built-in team:\n```text\nPlayer Name\n...```" + _saved_teams_hint(channel))
    active_setups[channel.id] = ("awaiting_team2_xi", state)


# Step 5: XI Verification UI (the XIs are the LAST setup step, after the toss)

def _role_short(p):
    return (p.get("role") or "").replace("All-Rounder", "AR").replace("Bowler", "BWL").replace("Batter", "BAT").replace("_", " ")


def _finalize_captain(state, team_num, name):
    """Lock in the captain for a team and apply the +1 boost to its roster."""
    if team_num == 1:
        state.t1_captain = name
        state.t1_roster = apply_captain_boost(state.t1_roster, name)
    else:
        state.t2_captain = name
        state.t2_roster = apply_captain_boost(state.t2_roster, name)


class CaptainSelectView(discord.ui.View):
    """Pick the captain from a locked XI. The chosen player gets +1 to their main skill
    (an all-rounder's stronger suit; bat==bowl -> random). `after(channel, state)` is the
    coroutine that continues setup once a captain is chosen."""
    def __init__(self, state, channel, team_num, players, after):
        super().__init__(timeout=120)
        self.state = state
        self.channel = channel
        self.team_num = team_num
        self.after = after
        opts = [discord.SelectOption(label=p["name"][:100], description=_role_short(p)[:100], value=p["name"])
                for p in players[:25]]
        sel = discord.ui.Select(placeholder="🧢 Choose your Captain...", options=opts)
        sel.callback = self._pick
        self.add_item(sel)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if not await _setup_cancelled_check(self)(interaction):
            return False
        owner = self.state.p1_id if self.team_num == 1 else (getattr(self.state, "p2_id", None) or self.state.p1_id)
        if interaction.user.id != owner and interaction.user.id != getattr(self.state, "manager_id", None):
            await interaction.response.send_message("❌ Only this team's owner can choose the captain.", ephemeral=True)
            return False
        return True

    async def _pick(self, interaction: discord.Interaction):
        _finalize_captain(self.state, self.team_num, interaction.data["values"][0])
        roster = self.state.t1_roster if self.team_num == 1 else self.state.t2_roster
        await interaction.response.edit_message(content=captain_note(roster), view=None)
        await self.after(self.channel, self.state)


async def handle_captain_step(channel, state, team_num, players, after):
    """After an XI is locked: if a captain was named inline with '(C)', finalize and move
    on; otherwise ask who the captain is. `after(channel, state)` runs once one is set."""
    chosen = getattr(state, "t1_captain" if team_num == 1 else "t2_captain", None)
    if chosen and chosen in {p["name"] for p in players}:
        _finalize_captain(state, team_num, chosen)
        roster = state.t1_roster if team_num == 1 else state.t2_roster
        await channel.send(captain_note(roster))
        return await after(channel, state)
    owner_id = state.p1_id if team_num == 1 else (getattr(state, "p2_id", None) or state.p1_id)
    await channel.send(
        f"🧢 <@{owner_id}> — **Who is your Captain?** They get a **boost** to their main skill.\n"
        f"-# Tip: next time put `(C)` after a name in your XI to set the captain inline and skip this step.",
        view=CaptainSelectView(state, channel, team_num, players, after))


class Team1VerifyView(discord.ui.View):
    def __init__(self, state, channel, players):
        super().__init__(timeout=120)
        self.state = state
        self.channel = channel
        self.players = players
    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return await _setup_cancelled_check(self)(interaction)
    @discord.ui.button(label="✅ Confirm XI", style=discord.ButtonStyle.success)
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.state.p1_id: return await interaction.response.send_message("Only Team 1 can confirm.", ephemeral=True)
        self.state.t1_roster = self.players
        await interaction.response.defer()
        await interaction.message.edit(view=None)
        await self.channel.send("✅ **Team 1 XI confirmed!**")
        await handle_captain_step(self.channel, self.state, 1, self.players, after_team1_xi)
    @discord.ui.button(label="✏️ Re-enter XI", style=discord.ButtonStyle.danger)
    async def redo(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.state.p1_id: return
        await interaction.response.defer()
        await interaction.message.edit(view=None)
        await ask_team1_xi(self.channel, self.state)

class Team2VerifyView(discord.ui.View):
    def __init__(self, state, channel, players):
        super().__init__(timeout=120)
        self.state = state
        self.channel = channel
        self.players = players
    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return await _setup_cancelled_check(self)(interaction)
    @discord.ui.button(label="✅ Confirm XI", style=discord.ButtonStyle.success)
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button):
        target_id = self.state.p2_id if self.state.p2_id else self.state.p1_id
        if interaction.user.id != target_id: return await interaction.response.send_message("Only Team 2 can confirm.", ephemeral=True)
        self.state.t2_roster = self.players
        await interaction.response.defer()
        await interaction.message.edit(view=None)
        await self.channel.send("✅ **Team 2 XI confirmed!**")
        await handle_captain_step(self.channel, self.state, 2, self.players, start_match)
    @discord.ui.button(label="✏️ Re-enter XI", style=discord.ButtonStyle.danger)
    async def redo(self, interaction: discord.Interaction, button: discord.ui.Button):
        target_id = self.state.p2_id if self.state.p2_id else self.state.p1_id
        if interaction.user.id != target_id: return
        await interaction.response.defer()
        await interaction.message.edit(view=None)
        await ask_team2_xi(self.channel, self.state)
        
async def prompt_tournament_xi(channel, state, team_num):
    """Tournament XI selection: paste the 11 (order = batting order, optional '(C)'
    captain marker) or hit  Use Default XI. Replaces the old one-by-one dropdown
    picker. Validates: every name in the (injury-filtered) squad, no duplicates,
    exactly 11, and a wicket-keeper present."""
    owner_id = state.p1_id if team_num == 1 else state.p2_id
    t_name = state.t1_name if team_num == 1 else state.t2_name
    squad = state.t1_squad if team_num == 1 else state.t2_squad
    default_xi = getattr(state, f"t{team_num}_default_xi", None)
    default_cap = getattr(state, f"t{team_num}_default_captain", None)
    default_subs = getattr(state, f"t{team_num}_default_subs", None) or []
    impact_on = getattr(state, "impact_player", False)

    async def _lock_xi(xi, captain_name, via, subs=None):
        remaining = [p for p in squad if p not in xi and not p.get("injured")]
        if team_num == 1:
            state.t1_roster = xi; state.t1_subs = list(subs) if subs else []
        else:
            state.t2_roster = xi; state.t2_subs = list(subs) if subs else []

        async def _after(ch, st):
            if impact_on and not subs and remaining:
                v = TournamentSubSelectView(st, ch, team_num, remaining)
                await ch.send(v.get_msg_content(), view=v)
            elif team_num == 1:
                await prompt_tournament_xi(ch, st, 2)
            else:
                await start_match(ch, st)

        locked = f"✅ **{t_name} XI locked** ({via}):\n" + format_xi_display(xi)
        if subs:
            locked += "\n🔄 Impact Subs: " + ", ".join(f"**{p['name']}**" for p in subs)
        await channel.send(locked)
        if captain_name and captain_name in {p["name"] for p in xi}:
            setattr(state, f"t{team_num}_captain", captain_name)
        await handle_captain_step(channel, state, team_num, xi, _after)

    # prompt message: instructions + the squad for reference
    inj_note = ""
    full_squad = state.t1_squad if team_num == 1 else state.t2_squad
    msg = (f"📋 <@{owner_id}> (or Manager) — **{t_name} XI Selection**\n"
           f"**Paste your XI below** — 11 names, one per line. "
           f"⚠️ The order is your exact **batting order**; add `(C)` after a name to set the captain.\n")
    if impact_on:
        msg += "🔄 Lines 12-16 (optional): your **Impact Subs** — skips the sub picker.\n"
    if default_xi:
        msg += "…or press ✅ **Use Default XI** (also works by typing `default`)"
        msg += f" — includes its {len(default_subs)} saved Impact Sub(s).\n" if default_subs else ".\n"
    elif (getattr(state, 'tournament_server_id', None)
          and (getattr(state, f't{team_num}_default_xi', 'x') is None)):
        msg += "-# *(saved default XI unavailable: player injured or no longer in squad)*\n"
    msg += "\n**Squad:** " + " · ".join(p["name"] for p in squad)

    view = discord.ui.View(timeout=None)
    view.done = False
    if default_xi:
        btn = discord.ui.Button(label="✅ Use Default XI", style=discord.ButtonStyle.success)

        async def _use_default(inter: discord.Interaction):
            if inter.user.id != owner_id and inter.user.id != getattr(state, "manager_id", None):
                return await inter.response.send_message("❌ Only the Team Owner or Manager can pick this XI.", ephemeral=True)
            if view.done:
                return await inter.response.defer()
            view.done = True
            try:
                await inter.response.edit_message(view=None)
            except discord.HTTPException:
                pass
            await _lock_xi(list(default_xi), default_cap, "default XI", subs=default_subs)
        btn.callback = _use_default
        view.add_item(btn)

    await channel.send(msg, view=view if default_xi else None)

    def _check(m):
        return (m.channel.id == channel.id and not m.author.bot
                and m.author.id in (owner_id, getattr(state, "manager_id", None)))

    while not view.done:
        # Abort silently if this setup was cancelled/replaced (endmatch, new match...).
        cur = active_setups.get(channel.id)
        if not cur or cur[1] is not state:
            return
        try:
            reply = await bot.wait_for("message", timeout=300, check=_check)
        except asyncio.TimeoutError:
            continue   # no hard timeout - same behaviour as the old no-timeout picker
        if view.done:
            return
        content = reply.content.strip()
        if content.lower() in ("default", "default xi", "d"):
            if default_xi:
                view.done = True
                return await _lock_xi(list(default_xi), default_cap, "default XI", subs=default_subs)
            await reply.reply("❌ No valid default XI saved for this team — paste the 11 names instead.")
            continue
        lines = [l for l in content.split("\n") if l.strip()]
        if len(lines) < 8:
            continue   # ordinary chat - ignore, keep waiting for a pasted XI
        found, missing, cap_name, cap_err, _low = parse_pasted_roster(
            content, squad, max_lines=16 if impact_on else 13)
        xi, subs = found[:11], found[11:]
        errs = []
        if missing:
            errs.append("Not in the (fit) squad: " + ", ".join(f"**{n}**" for n in missing[:6]))
        if len(found) < 11:
            errs.append(f"Need at least **11** players — found **{len(found)}**.")
        if not impact_on and len(found) > 11:
            errs.append(f"No Impact Player rule in this tournament — paste exactly 11 (found {len(found)}).")
        if cap_err == "multiple":
            errs.append("Multiple `(C)` markers — mark exactly one captain (or none).")
        if cap_name and len(found) >= 11 and cap_name not in {p["name"] for p in xi}:
            errs.append(f"Captain **{cap_name}** is among the impact subs — the `(C)` goes on one of the first 11.")
        if len(xi) == 11 and not _has_wk(xi):
            errs.append("No **Wicket-Keeper** in the XI — include a `WK`-role player.")
        if errs:
            await reply.reply("❌ **Invalid XI:**\n• " + "\n• ".join(errs) + "\n*Fix and paste again.*")
            continue
        view.done = True
        for item in view.children:
            item.disabled = True
        return await _lock_xi(xi, cap_name, "typed", subs=subs if impact_on else None)


# (The old one-by-one TournamentXIView dropdown picker was replaced by the
#  paste / default-XI flow in prompt_tournament_xi above.)


class TournamentSubSelectView(discord.ui.View):
    def __init__(self, state, channel, team_num, remaining):
        # No timeout - same reason as TournamentXIView: don't let the picker expire
        # mid-selection.
        super().__init__(timeout=None)
        self.state = state
        self.channel = channel
        self.team_num = team_num
        self.remaining = remaining
        self.owner_id = state.p1_id if team_num == 1 else state.p2_id
        self.selected_subs = []
        self.max_subs = min(5, len(remaining))
        self.update_ui()

    def update_ui(self):
        self.clear_items()
        if len(self.selected_subs) < self.max_subs:
            options = []
            for p in self.remaining:
                if p not in self.selected_subs:
                    role_short = p["role"].replace("All-Rounder", "AR").replace("Bowler", "BWL").replace("Batter", "BAT").replace("_", " ")
                    options.append(discord.SelectOption(label=p["name"], description=role_short, value=p["name"]))
            if options:
                select = discord.ui.Select(placeholder=f"Add Impact Sub {len(self.selected_subs)+1}...", options=options[:25])
                select.callback = self.select_cb
                self.add_item(select)

        btn_undo = discord.ui.Button(label="Remove Last", style=discord.ButtonStyle.danger, disabled=len(self.selected_subs) == 0)
        btn_undo.callback = self.undo_cb
        self.add_item(btn_undo)

        btn_confirm = discord.ui.Button(label="Confirm Subs", style=discord.ButtonStyle.success)
        btn_confirm.callback = self.confirm_cb
        self.add_item(btn_confirm)

    async def interaction_check(self, interaction: discord.Interaction):
        if interaction.user.id != self.owner_id and interaction.user.id != getattr(self.state, "manager_id", None):
            await interaction.response.send_message("❌ Only the Team Owner or Manager can select subs.", ephemeral=True)
            return False
        return True

    def get_msg_content(self):
        t_name = self.state.t1_name if self.team_num == 1 else self.state.t2_name
        msg = f"🔄 <@{self.owner_id}> (or Manager) — **{t_name} Impact Subs**\n"
        msg += f"Select up to **{self.max_subs} sub(s)** from your remaining squad, or click **Confirm Subs** with 0 to play without subs.\n\n"
        if self.selected_subs:
            for i, p in enumerate(self.selected_subs, 1):
                role_short = p["role"].replace("All-Rounder", "AR").replace("Bowler", "BWL").replace("Batter", "BAT").replace("_", " ")
                msg += f"`{i:>2}.` **{p['name']}** — {role_short}\n"
        else:
            msg += "*No subs selected yet.*\n"
        return msg

    async def _safe_edit(self, interaction: discord.Interaction, *, content=None, view=None):
        # Survive a dead interaction token (10062) by falling back to a bot-token
        # message edit, so a stalled/restarted loop never crashes the picker.
        content = self.get_msg_content() if content is None else content
        try:
            await interaction.response.edit_message(content=content, view=view)
        except discord.NotFound:
            try:
                await interaction.message.edit(content=content, view=view)
            except discord.HTTPException:
                pass

    async def select_cb(self, interaction: discord.Interaction):
        val = interaction.data["values"][0]
        player = next(p for p in self.remaining if p["name"] == val)
        self.selected_subs.append(player)
        self.update_ui()
        await self._safe_edit(interaction, view=self)

    async def undo_cb(self, interaction: discord.Interaction):
        self.selected_subs.pop()
        self.update_ui()
        await self._safe_edit(interaction, view=self)

    async def confirm_cb(self, interaction: discord.Interaction):
        t_name = self.state.t1_name if self.team_num == 1 else self.state.t2_name
        msg = f"✅ **{t_name} Impact Subs Confirmed!** ({len(self.selected_subs)} selected)"
        # Guard the edit so a dead token can't stall the hand-off to the next step.
        await self._safe_edit(interaction, content=msg, view=None)
        if self.team_num == 1:
            self.state.t1_subs = self.selected_subs
            await prompt_tournament_xi(self.channel, self.state, 2)
        else:
            self.state.t2_subs = self.selected_subs
            await start_match(self.channel, self.state)


# Step 3: Pitch & Weather Select

async def ask_pitch_and_weather(channel, state):
    await channel.send(f"🏟️ <@{state.home_team_id}> (**{state.t1_name}** — Home Team) — Select **Pitch & Weather** conditions:", view=PitchWeatherView(state, channel))

async def proceed_to_conditions(channel, state):
    """Tournament matches in auto/home conditions mode have pitch+weather preset -> skip the
    picker and go straight to the toss. Manual mode (and casual/draft) still asks."""
    if getattr(state, "conditions_preset", False) and getattr(state, "pitch", None) and getattr(state, "weather", None):
        await channel.send(f"🏟️ **Pitch:** {state.pitch}  ·  🌤️ **Weather:** {state.weather}\n\nProceeding to the **toss**...")
        await begin_pre_toss(channel, state)
    else:
        await ask_pitch_and_weather(channel, state)

class PitchWeatherView(discord.ui.View):
    def __init__(self, state, channel):
        super().__init__(timeout=120)
        self.state = state
        self.channel = channel
        self.s_pitch = None
        self.s_weather = None
        # Test only: pick Red (day) or Pink (day-night) ball. None = not yet chosen (gates proceed).
        self._is_test = getattr(state, "format_overs", 20) == 90
        self.s_pink = None if self._is_test else False
        if self._is_test:
            ball_sel = discord.ui.Select(placeholder="🏏 Ball Type (Day or Day-Night)...", row=2, options=[
                discord.SelectOption(label="Red Ball — Day Test", value="red", emoji="🔴"),
                discord.SelectOption(label="Pink Ball — Day-Night Test", value="pink", emoji="<:pink:1518481735266996255>",
                                     description="Swings & seams under lights — twilight is lethal for pace"),
            ])
            ball_sel.callback = self._ball_cb
            self.add_item(ball_sel)
    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return await _setup_cancelled_check(self)(interaction)
        

    async def _ball_cb(self, interaction):
        if interaction.user.id != self.state.home_team_id and interaction.user.id != getattr(self.state, "manager_id", None):
            return
        self.s_pink = (interaction.data["values"][0] == "pink")
        await interaction.response.defer()
        await self.check_proceed(interaction)

    @discord.ui.select(placeholder="🏏 Select Pitch Type...", row=0, options=[
        discord.SelectOption(label="Flat — Batting Paradise", value="Flat", emoji="🟩"),
        discord.SelectOption(label="Green — Seam & Swing", value="Green", emoji="🌿"),
        discord.SelectOption(label="Dry — Hard & Cracking", value="Dry", emoji="🏜️"),
        discord.SelectOption(label="Dusty — Spin Friendly", value="Dusty", emoji="🌾"),
        discord.SelectOption(label="Hard — Bounce & Pace", value="Hard", emoji="🪨"),
        discord.SelectOption(label="Sporting — Even Contest", value="Sporting", emoji="🏏"),
        discord.SelectOption(label="Balanced — Fair Fight", value="Balanced", emoji="🎯"),
        discord.SelectOption(label="Soft — Slow & Low", value="Soft", emoji="🧽"),
        discord.SelectOption(label="Cracked — Uneven Bounce", value="Cracked", emoji="🕸️"),
        discord.SelectOption(label="Damp — Early Seam", value="Damp", emoji="💧"),
        discord.SelectOption(label="Dead — Absolute Road", value="Dead", emoji="🛣️"),
        discord.SelectOption(label="Worn — Late Spin", value="Worn", emoji="🕰️"),
        discord.SelectOption(label="Turning — Sharp Spin", value="Turning", emoji="🌀"),
        discord.SelectOption(label="Two-Paced — Variable Speed", value="Two-Paced", emoji="⚖️"),
        discord.SelectOption(label="Slow — Hard to Score", value="Slow", emoji="🐢"),
        discord.SelectOption(label="Bouncy — Extra Carry", value="Bouncy", emoji="🦘"),
        discord.SelectOption(label="Sticky — Unplayable", value="Sticky", emoji="🍯")
    ])
    async def pitch_cb(self, interaction, select):
        if interaction.user.id != self.state.home_team_id and interaction.user.id != getattr(self.state, "manager_id", None): return
        self.s_pitch = select.values[0]
        await interaction.response.defer()
        await self.check_proceed(interaction)

    @discord.ui.select(placeholder="🌤️ Select Weather...", row=1, options=[
        discord.SelectOption(label="Clear — Ideal Batting", value="Clear", emoji="☀️"),
        discord.SelectOption(label="Cloudy — Balanced", value="Cloudy", emoji="⛅"),
        discord.SelectOption(label="Overcast — Heavy Swing", value="Overcast", emoji="☁️"),
        discord.SelectOption(label="Humid — Sweaty & Swing", value="Humid", emoji="🥵"),
        discord.SelectOption(label="Dry Heat — Late Spin", value="Dry Heat", emoji="🏜️"),
        discord.SelectOption(label="Windy — Fast Swing", value="Windy", emoji="🌬️"),
        discord.SelectOption(label="Light Rain — Wet Ball", value="Light Rain", emoji="🌦️"),
        discord.SelectOption(label="Drizzle — Slippery", value="Drizzle", emoji="🌧️"),
        discord.SelectOption(label="Heavy Rain — DLS Active", value="Heavy Rain", emoji="⛈️"),
        discord.SelectOption(label="Thunderstorm — Severe DLS", value="Thunderstorm", emoji="🌩️")
    ])
    async def weather_cb(self, interaction, select):
        if interaction.user.id != self.state.home_team_id and interaction.user.id != getattr(self.state, "manager_id", None): return
        self.s_weather = select.values[0]
        await interaction.response.defer()
        await self.check_proceed(interaction)

    async def check_proceed(self, interaction):
        if not (self.s_pitch and self.s_weather):
            return
        if self._is_test and self.s_pink is None:
            return  # wait until the Red/Pink ball is chosen
        self.state.pitch = self.s_pitch
        self.state.weather = self.s_weather
        self.state.pink_ball = bool(self.s_pink)
        await interaction.message.edit(view=None)
        note = " *(DLS rules active)*" if self.state.weather == "Rain Threat" else ""
        ball_txt = "  ·  <:pink:1518481735266996255> **Pink Ball (Day-Night)**" if self.s_pink else ("  ·  🔴 Red Ball" if self._is_test else "")
        await self.channel.send(f"✅ Pitch: **{self.s_pitch}** | Weather: **{self.s_weather}**{ball_txt}{note}\n\nProceeding to the **toss**...")
        await begin_pre_toss(self.channel, self.state)


# Step 4: Toss Engine (runs BEFORE the XIs so captains can shape their 11 around it)

async def begin_pre_toss(channel, state):
    """Interactive toss on the setup state. The result (winner + Bat/Bowl choice)
    is stored on the state; start_match applies it once the XIs are locked."""
    if getattr(state, 'sim_only', False):
        # /simulatematch rolls its own toss at sim time - nothing to ask here.
        return await continue_to_xi(channel, state)
    if state.p2_id is None:
        # vs AI: auto coin flip, the human only decides if they win it
        if random.choice([True, False]):
            state.toss_winner_id = state.p1_id
            await channel.send(f"🪙 **Toss!** You won the toss, <@{state.p1_id}>. Select your decision:", view=PreTossDecisionView(state, channel))
        else:
            state.toss_winner_id = None   # AI (team 2) won
            state.toss_choice = random.choice(["Bat", "Bowl"])
            await channel.send(f"🪙 **Toss!** AI wins and elects to **{state.toss_choice} First**!")
            await continue_to_xi(channel, state)
    else:
        await channel.send(f"🪙 **Toss Time!** <@{state.p2_id}> — call the coin!", view=PreTossCallView(state, channel))


class PreTossCallView(discord.ui.View):
    """Pre-XI toss: the opponent calls the coin while both XIs are still open."""
    def __init__(self, state, channel):
        super().__init__(timeout=300)
        self.state = state
        self.channel = channel
    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return await _setup_cancelled_check(self)(interaction)
    async def handle_call(self, interaction, call):
        if interaction.user.id != self.state.p2_id and interaction.user.id != getattr(self.state, "manager_id", None): return
        flip = random.choice(["Heads", "Tails"])
        self.state.toss_winner_id = self.state.p2_id if call == flip else self.state.p1_id
        await interaction.response.defer()
        await interaction.message.edit(view=None)
        await interaction.channel.send(f"🪙 Landed on **{flip}**! <@{self.state.toss_winner_id}> wins the toss — choose:", view=PreTossDecisionView(self.state, self.channel))
    @discord.ui.button(label="Heads", style=discord.ButtonStyle.primary)
    async def heads(self, interaction, button): await self.handle_call(interaction, "Heads")
    @discord.ui.button(label="Tails", style=discord.ButtonStyle.secondary)
    async def tails(self, interaction, button): await self.handle_call(interaction, "Tails")


class PreTossDecisionView(discord.ui.View):
    """Toss winner picks Bat/Bowl; the XIs are entered after this."""
    def __init__(self, state, channel):
        super().__init__(timeout=300)
        self.state = state
        self.channel = channel
    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if not await _setup_cancelled_check(self)(interaction):
            return False
        if interaction.user.id != self.state.toss_winner_id and interaction.user.id != getattr(self.state, "manager_id", None):
            await interaction.response.send_message("Not your turn.", ephemeral=True)
            return False
        return True
    async def finalize_toss(self, interaction, choice):
        self.state.toss_choice = choice
        await interaction.response.defer()
        await interaction.message.edit(view=None)
        win_name = self.state.t1_name if self.state.toss_winner_id == self.state.p1_id else self.state.t2_name
        await self.channel.send(f"🪙 **{win_name}** win the toss and elect to **{choice.lower()} first**!")
        await continue_to_xi(self.channel, self.state)
    @discord.ui.button(label="🏏 Bat First", style=discord.ButtonStyle.success)
    async def bat(self, interaction, button): await self.finalize_toss(interaction, "Bat")
    @discord.ui.button(label="🎯 Bowl First", style=discord.ButtonStyle.danger)
    async def bowl(self, interaction, button): await self.finalize_toss(interaction, "Bowl")


async def continue_to_xi(channel, state):
    """After the toss: collect the XIs - or start straight away if they're already
    locked (draft and player-test matches hand their rosters in pre-made)."""
    if state.t1_roster and state.t2_roster:
        return await start_match(channel, state)
    if getattr(state, "tournament_server_id", None):
        return await prompt_tournament_xi(channel, state, 1)
    await ask_team1_xi(channel, state)


async def after_team1_xi(channel, state):
    """Continuation once Team 1's XI + captain are locked. An AI opponent's roster
    was preset at the name step, so the match can start immediately."""
    if state.t2_roster:
        return await start_match(channel, state)
    await ask_team2_xi(channel, state)


# Final step: build the match object and start play (the toss already ran pre-XI)

async def start_match(channel, state):
    # The setup phase is over the moment we get here. The manual flow deletes its own
    # active_setups entry at each stage, but the tournament flow's ("tournament_setup")
    # entry is button-driven and had nothing to clear it - it survived the whole match and
    # the reaper then posted a bogus "Match cancelled" 10 minutes after a completed game
    # (and kept the channel marked busy until then). Clear it here for every flow.
    active_setups.pop(channel.id, None)

    # Test format (90 overs) uses a completely different simulation engine
    if state.format_overs == 90:
        return await _begin_test_match(channel, state)

    _sid = getattr(state, "tournament_server_id", None) or (str(channel.guild.id) if getattr(channel, "guild", None) else None)
    t1 = {"name": state.t1_name, "players": with_captain(apply_tournament_boosts(apply_server_overrides(state.t1_roster, _sid))), "subs": apply_tournament_boosts(apply_server_overrides(getattr(state, 't1_subs', []), _sid)), "color": getattr(state, 't1_color', '#6B7280')}
    t2 = {"name": state.t2_name, "players": with_captain(apply_tournament_boosts(apply_server_overrides(state.t2_roster, _sid))), "subs": apply_tournament_boosts(apply_server_overrides(getattr(state, 't2_subs', []), _sid)), "color": getattr(state, 't2_color', '#6B7280')}

    match = CricketMatch(state.p1, state.p2, state.p1_id, state.p2_id, t1, t2, state.format_overs, state.pitch, state.weather)
    match.impact_player = state.impact_player
    match.is_player_test = getattr(state, "is_player_test", False)
    match.tournament_server_id = getattr(state, "tournament_server_id", None)
    match.tournament_match_id = getattr(state, "tournament_match_id", None)
    match.manager_id = getattr(state, "manager_id", None)
    match.tournament_name = getattr(state, "tournament_name", "TOURNAMENT")
    match.tournament_type = getattr(state, "tournament_type", None)
    # Draft mode: carry the result-recording info so the leaderboard updates on finish
    if getattr(state, "is_draft", False):
        match.is_draft = True
        match.draft_host_id = state.draft_host_id
        match.draft_host_name = state.draft_host_name
        match.draft_opp_id = state.draft_opp_id      # None == vs AI
        match.draft_opp_name = state.draft_opp_name
        match.draft_host_team = state.t1_name        # team1 is always the host
    active_games[channel.id] = match
    # Setup is done - hand the cancellation baton to active_games (play views guard on it).
    setup_states.pop(channel.id, None)

    if getattr(state, 'sim_only', False):
        match.sim_only = True
        match.simulation_mode = "whole_match"
        match.verbose = False
        
        winner_name = random.choice([match.team1["name"], match.team2["name"]])
        decision = random.choice(["Bat", "Bowl"])
        await channel.send(f"🪙 **Toss!** **{winner_name}** wins the toss and elects to **{decision}** first!\n*Simulating match in the background... ⚙️*")
        
        if winner_name == match.team1["name"]:
            match.batting_first_id = match.p1_id
            match.bowling_first_id = match.p1_id
            t_bat = match.team1 if decision == "Bat" else match.team2
            t_bowl = match.team2 if decision == "Bat" else match.team1
        else:
            match.batting_first_id = match.p1_id
            match.bowling_first_id = match.p1_id
            t_bat = match.team2 if decision == "Bat" else match.team1
            t_bowl = match.team1 if decision == "Bat" else match.team2
            
        match.innings1 = InningsState(t_bat, t_bowl)
        match.current_innings = match.innings1
        
        await loop_entire_match_simulation(channel, match)
        return

    # Apply the pre-XI toss result (winner None = the AI side, team 2).
    match.toss_winner = state.toss_winner_id
    apply_toss_decision(match, state.toss_choice)
    win_name = match.team1["name"] if state.toss_winner_id == match.p1_id else match.team2["name"]
    lose_name = match.team2["name"] if state.toss_winner_id == match.p1_id else match.team1["name"]
    bat_name = win_name if state.toss_choice == "Bat" else lose_name
    await channel.send(f"🪙 Toss recap: **{win_name}** chose to **{state.toss_choice.lower()} first** — **{bat_name}** will bat. Let's play!")
    await prompt_bowler_then_hub(channel, match)

class TossCallView(discord.ui.View):
    def __init__(self, match):
        super().__init__(timeout=300)
        self.match = match
    async def handle_call(self, interaction, call):
        if interaction.user.id != self.match.p2_id and interaction.user.id != getattr(self.match, "manager_id", None): return
        flip = random.choice(["Heads", "Tails"])
        self.match.toss_winner = interaction.user.id if call == flip else self.match.p1_id
        await interaction.response.defer()
        await interaction.message.edit(view=None)
        await interaction.channel.send(f"🪙 Landed on **{flip}**! <@{self.match.toss_winner}> wins the toss — choose:", view=TossDecisionView(self.match))
    @discord.ui.button(label="Heads", style=discord.ButtonStyle.primary)
    async def heads(self, interaction, button): await self.handle_call(interaction, "Heads")
    @discord.ui.button(label="Tails", style=discord.ButtonStyle.secondary)
    async def tails(self, interaction, button): await self.handle_call(interaction, "Tails")

def apply_toss_decision(match, choice):
    """Set batting/bowling order + innings1 from the toss winner's Bat/Bowl choice."""
    if choice == "Bat":
        match.batting_first_id = match.toss_winner
        match.bowling_first_id = match.p1_id if match.toss_winner == match.p2_id else match.p2_id
        t_bat = match.team1 if match.toss_winner == match.p1_id else match.team2
        t_bowl = match.team2 if match.toss_winner == match.p1_id else match.team1
    else:
        match.bowling_first_id = match.toss_winner
        match.batting_first_id = match.p1_id if match.toss_winner == match.p2_id else match.p2_id
        t_bowl = match.team1 if match.toss_winner == match.p1_id else match.team2
        t_bat = match.team2 if match.toss_winner == match.p1_id else match.team1
    match.innings1 = InningsState(t_bat, t_bowl)
    match.current_innings = match.innings1


class TossDecisionView(discord.ui.View):
    def __init__(self, match):
        super().__init__(timeout=300)
        self.match = match
        
    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.channel.id not in active_games or active_games[interaction.channel.id] != self.match:
            await interaction.response.send_message("❌ This match has been ended.", ephemeral=True)
            return False
        if interaction.user.id != self.match.toss_winner and interaction.user.id != getattr(self.match, "manager_id", None):
            await interaction.response.send_message("Not your turn.", ephemeral=True)
            return False
        return True
        
    async def finalize_toss(self, interaction, choice):
        apply_toss_decision(self.match, choice)
        await interaction.response.defer()
        await interaction.message.edit(view=None)
        if getattr(self.match, "is_club", False):
            await prompt_club_openers(interaction, self.match)
        else:
            await prompt_bowler_then_hub(interaction, self.match)
    @discord.ui.button(label="🏏 Bat First", style=discord.ButtonStyle.success)
    async def bat(self, interaction, button): await self.finalize_toss(interaction, "Bat")
    @discord.ui.button(label="🎯 Bowl First", style=discord.ButtonStyle.danger)
    async def bowl(self, interaction, button): await self.finalize_toss(interaction, "Bowl")


def _bind_later_names():
    """Called by cricverse/__init__.py once every module has loaded: these
    names are defined in modules later in the load order."""
    global _begin_test_match
    from cricverse.test_match import _begin_test_match
