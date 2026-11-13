"""Player search, lists, and the add/update player modals."""
import discord
from discord import app_commands
import random
import difflib
import io
from core.subscription_manager import (
    get_auth_admins, get_all_players, add_player, update_player, get_tier_status,
    is_ratings_channel, set_server_override, reset_server_override, get_server_overrides,
)
from core.owners import OWNER_IDS
from cricverse.state import bot
from cricverse.views.setup import _has_wk


# ---- Public database search ----

def _can_see_ratings(user_id: int, channel_id: int) -> bool:
    if user_id in OWNER_IDS:
        return True
    if str(user_id) in get_auth_admins():
        return is_ratings_channel(str(channel_id))
    return False


def _is_server_pro(user, guild) -> bool:
    """True for 'server pros' - the owner, server/auth admins, or Server Pro tier
    users (same set that manages saved teams). Used to gate the toss/bat-first win%
    in the conditions tracker; excluded for everyone else."""
    try:
        if user.id in OWNER_IDS:
            return True
        if guild and getattr(user, "guild_permissions", None) and user.guild_permissions.administrator:
            return True
        if str(user.id) in get_auth_admins():
            return True
        sid = str(guild.id) if guild else ""
        return get_tier_status(str(user.id), sid)[0] == "Server Pro"
    except Exception:
        return False

async def send_player_profile(interaction, player: dict, show_ratings: bool = True):
    if show_ratings:
        embed = discord.Embed(title=f"🏏 Player Profile: {player['name']}", color=0x1D4ED8)
        embed.add_field(name="🔥 Batting", value=f"`{player['bat']}`", inline=True)
        embed.add_field(name="🎯 Bowling", value=f"`{player['bowl']}`", inline=True)
        embed.add_field(name="📋 Role", value=player["role"].replace("_", " "), inline=True)
        embed.add_field(name="🧠 Archetype", value=player["archetype"], inline=True)
    else:
        role_str = _ROLE_DISPLAY.get(player.get("role", ""), player.get("role", "Unknown"))
        embed = discord.Embed(title=f"🏏 {player['name']}", color=0x1D4ED8)
        embed.add_field(name="📋 Role", value=role_str, inline=False)
        embed.description = "*Use `/match` to pick this player and put them to the test!*"
    await interaction.followup.send(embed=embed)

@bot.tree.command(name="searchplayer", description="Search for a player in the Cloud DB.")
async def searchplayer(interaction: discord.Interaction, name: str):
    await interaction.response.defer()
    search_query = name.strip()
    all_players = get_all_players()
    player_names = [p["name"] for p in all_players]

    if not all_players:
        return await interaction.followup.send("❌ Error: Cache is empty.")

    show_ratings = _can_see_ratings(interaction.user.id, interaction.channel_id)

    exact = next((p for p in all_players if p["name"].lower() == search_query.lower()), None)
    if exact:
        return await send_player_profile(interaction, exact, show_ratings)

    subs = [p for p in all_players if search_query.lower() in p["name"].lower()]
    fuzz = difflib.get_close_matches(search_query, player_names, n=1, cutoff=0.2)

    if not subs and not fuzz:
        return await interaction.followup.send(f"❌ Player `{search_query}` not found in the database.")

    if fuzz:
        best_name = fuzz[0]
    else:
        best_name = subs[0]["name"]

    if len(subs) == 1 and not fuzz:
        return await send_player_profile(interaction, subs[0], show_ratings)

    other = [p["name"] for p in subs if p["name"] != best_name]
    msg = f"🔍 **Not found exactly.**\n💡 **Best Match:** `{best_name}`\n👉 Rerun: `/searchplayer name: {best_name}`"
    if other:
        msg += "\n\n📂 **Alternatives:**\n" + "\n".join(f"• {o}" for o in other[:5])
    await interaction.followup.send(msg)


# Player list helpers

_ROLE_DISPLAY = {
    "Batter":               "Batter",
    "Batter_WK":            "WK-Batter",
    "Bowler_Pace":          "Pace Bowler",
    "Bowler_Spin_Off":      "Off-Spin Bowler",
    "Bowler_Spin_Leg":      "Leg-Spin Bowler",
    "All-Rounder_Pace":     "Pace All-Rounder",
    "All-Rounder_Spin_Off": "Off-Spin All-Rounder",
    "All-Rounder_Spin_Leg": "Leg-Spin All-Rounder",
}

def _player_overall(p: dict) -> float:
    bat  = float(p.get("bat",  50))
    bowl = float(p.get("bowl", 50))
    ovr  = max(bat, bowl)   # judge every role by primary strength
    if p.get("role", "").startswith("All-Rounder"):
        # dual-threat bonus: second skill only counts once it's a real weapon (70+),
        # capped at +2 so an AR never leapfrogs a clearly better specialist
        ovr += min(2.0, 0.10 * max(0.0, min(bat, bowl) - 70.0))
    return min(ovr, 99.0)

def _best_xi(squad: list, n: int = 11, min_bowlers: int = 5) -> list:
    """Pick the strongest BALANCED XI from a squad: top players by overall rating, but
    ensure at least `min_bowlers` who can bowl (swap the weakest pure batters for the
    best available bowlers if the top-n comes out batting-heavy)."""
    pool = sorted(squad, key=_player_overall, reverse=True)
    xi = list(pool[:n])
    def _bowls(p): r = p.get("role", ""); return "Bowler" in r or "All-Rounder" in r
    have = sum(1 for p in xi if _bowls(p))
    if have < min_bowlers:
        in_names = {p["name"] for p in xi}
        spare = [p for p in pool if _bowls(p) and p["name"] not in in_names]
        drop  = sorted([p for p in xi if not _bowls(p)], key=_player_overall)  # weakest batters first
        for i in range(min(min_bowlers - have, len(spare), len(drop))):
            xi.remove(drop[i]); xi.append(spare[i])
    return xi

def resolve_default_xi(team_data: dict, fit_squad: list):
    """A team's saved default XI resolved against the currently-FIT squad, in the
    saved (batting) order. Returns the list of player dicts, or None unless every
    one of the 11 names resolves to a fit squad member, uniquely, with a keeper -
    so an injured/transferred player automatically invalidates the default."""
    names = team_data.get("default_xi") or []
    if len(names) != 11:
        return None
    nobowl = {str(n).strip().lower() for n in team_data.get("default_nobowl", [])}
    by_name = {p["name"].lower(): p for p in fit_squad}
    xi, seen = [], set()
    for nm in names:
        p = by_name.get(str(nm).strip().lower())
        if not p or p["name"] in seen:
            return None
        # Re-apply the saved no-bowl 'L' - copy first so the shared squad dict is untouched.
        if p["name"].lower() in nobowl:
            p = {**p, "avoid_bowl": True}
        xi.append(p)
        seen.add(p["name"])
    if not _has_wk(xi):
        return None
    return xi


def resolve_default_subs(team_data: dict, fit_squad: list, xi: list):
    """The saved default IMPACT subs resolved against the fit squad - best-effort:
    invalid entries (injured / left squad / already in the XI) are silently dropped
    rather than invalidating the whole default. Capped at 5, like the sub picker."""
    names = team_data.get("default_impact") or []
    nobowl = {str(n).strip().lower() for n in team_data.get("default_nobowl", [])}
    xi_names = {p["name"] for p in xi}
    by_name = {p["name"].lower(): p for p in fit_squad}
    subs, seen = [], set()
    for nm in names:
        p = by_name.get(str(nm).strip().lower())
        if p and p["name"] not in xi_names and p["name"] not in seen:
            if p["name"].lower() in nobowl:
                p = {**p, "avoid_bowl": True}
            subs.append(p)
            seen.add(p["name"])
    return subs[:5]


def _batting_order(players: list) -> list:
    """Arrange an XI into a realistic batting order (the sim bats in roster order).

    Mostly driven by batting rating (better batters bat earlier) but shaped by role and
    archetype into a proper team sheet: aggressors/anchors open the top order, finishers
    sit at 5-7, all-rounders in the lower-middle, and bowlers form the tail (best-batting
    bowler first). Role weights dominate so a bowler never bats up top, but rating still
    decides within a band - a strong specialist always out-ranks a weak one."""
    def _pos(p):
        role = p.get("role", "")
        arch = p.get("archetype", "Standard")
        bat  = float(p.get("bat", 50))
        score = 100.0 - bat                       # better batters earlier
        if "Bowler" in role:        score += 80   # tail, no matter the rating
        elif "All-Rounder" in role: score += 35   # lower-middle (6-8)
        if arch == "Vaibhav":       score -= 8    # ultra-aggressor - bat him at the top
        elif arch == "Aggressor":   score -= 6    # push openers up a touch
        elif arch == "Anchor":      score -= 2    # top order
        elif arch == "Finisher":    score += 8    # slot finishers at 5-7
        return score
    return sorted(players, key=_pos)

def _build_playerlist_txt(players: list) -> str:
    tiers = {"LEGENDS": [], "ELITE": [], "GOLD": [], "SILVER": [], "BRONZE": [], "IRON": []}
    for p in players:
        ov = _player_overall(p)
        if   ov > 95: tiers["LEGENDS"].append(p)
        elif ov > 90: tiers["ELITE"].append(p)
        elif ov >= 85: tiers["GOLD"].append(p)
        elif ov >= 80: tiers["SILVER"].append(p)
        elif ov >= 70: tiers["BRONZE"].append(p)
        else:          tiers["IRON"].append(p)
    for lst in tiers.values():
        random.shuffle(lst)

    lines = [
        "═" * 52,
        f"  CricVerse Player Database  —  {len(players)} players",
        "═" * 52,
        "",
    ]
    tier_labels = {
        "LEGENDS": "👑  LEGENDS",
        "ELITE":   "⭐⭐⭐  ELITE",
        "GOLD":    "⭐⭐    GOLD",
        "SILVER":  "⭐      SILVER",
        "BRONZE":  "         BRONZE",
        "IRON":    "         IRON",
    }
    for tier, label in tier_labels.items():
        grp = tiers[tier]
        if not grp:
            continue
        lines.append(f"── {label} ({len(grp)}) " + "─" * max(1, 44 - len(label) - len(str(len(grp)))))
        for p in grp:
            lines.append(f"  {p['name']}")
        lines.append("")

    lines.append("═" * 52)
    from datetime import datetime, timezone
    lines.append(f"  Generated: {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}")
    lines.append("═" * 52)
    return "\n".join(lines)


def _build_playerlist_csv_txt(players: list) -> str:
    """Same tier grouping as _build_playerlist_txt, but names are comma-separated per tier."""
    tiers = {"LEGENDS": [], "ELITE": [], "GOLD": [], "SILVER": [], "BRONZE": [], "IRON": []}
    for p in players:
        ov = _player_overall(p)
        if   ov > 95: tiers["LEGENDS"].append(p)
        elif ov > 90: tiers["ELITE"].append(p)
        elif ov >= 85: tiers["GOLD"].append(p)
        elif ov >= 80: tiers["SILVER"].append(p)
        elif ov >= 70: tiers["BRONZE"].append(p)
        else:          tiers["IRON"].append(p)
    for lst in tiers.values():
        random.shuffle(lst)

    lines = [
        "═" * 52,
        f"  CricVerse Player Database  —  {len(players)} players",
        "═" * 52,
        "",
    ]
    tier_labels = {
        "LEGENDS": "👑  LEGENDS",
        "ELITE":   "⭐⭐⭐  ELITE",
        "GOLD":    "⭐⭐    GOLD",
        "SILVER":  "⭐      SILVER",
        "BRONZE":  "         BRONZE",
        "IRON":    "         IRON",
    }
    for tier, label in tier_labels.items():
        grp = tiers[tier]
        if not grp:
            continue
        lines.append(f"── {label} ({len(grp)}) " + "─" * max(1, 44 - len(label) - len(str(len(grp)))))
        lines.append(", ".join(p["name"] for p in grp))
        lines.append("")

    lines.append("═" * 52)
    from datetime import datetime, timezone
    lines.append(f"  Generated: {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}")
    lines.append("═" * 52)
    return "\n".join(lines)


def _build_playerlist_ratings_txt(players: list) -> str:
    """[OWNER] Full database WITH ratings - sorted by OVR. Separate from the ratings-hidden cv pl."""
    rows = sorted(players, key=lambda p: _player_overall(p), reverse=True)
    lines = [
        "═" * 88,
        f"  CricVerse Player Database — RATINGS  ·  {len(players)} players",
        "═" * 88,
        f"  {'#':>4}  {'NAME':<26}{'BAT':>4}{'BOWL':>5}{'OVR':>5}   {'ROLE':<28}{'ARCHETYPE'}",
        "─" * 88,
    ]
    for i, p in enumerate(rows, 1):
        lines.append(
            f"  {i:>4}  {str(p.get('name',''))[:25]:<26}"
            f"{int(p.get('bat',0)):>4}{int(p.get('bowl',0)):>5}{int(_player_overall(p)):>5}   "
            f"{str(p.get('role','')):<28}{p.get('archetype','')}"
        )
    lines.append("═" * 88)
    from datetime import datetime, timezone
    lines.append(f"  Generated: {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}")
    lines.append("═" * 88)
    return "\n".join(lines)


@bot.tree.command(name="playerlist", description="Download the full player database grouped by tier.")
async def playerlist_cmd(interaction: discord.Interaction):
    await interaction.response.defer()
    players = get_all_players()
    if not players:
        return await interaction.followup.send("❌ Player database is empty.")
    txt = _build_playerlist_txt(players)
    buf = io.BytesIO(txt.encode("utf-8"))
    buf.seek(0)
    await interaction.followup.send(
        f"📋 **Player Database** — {len(players)} players across 6 tiers.\nPlayers within each tier are shuffled.",
        file=discord.File(fp=buf, filename="cricverse_players.txt")
    )


@bot.tree.command(name="srating", description="[OWNER] Override a player's ratings for THIS server only (blank player = list · reset = clear).")
@app_commands.describe(
    player="Player name. Leave blank to LIST all overrides on this server.",
    bat="Batting rating 0-99 (this server only)",
    bowl="Bowling rating 0-99 (this server only)",
    role="Role override (this server only)",
    archetype="Archetype override (this server only)",
    reset="Remove this player's override on this server (back to global).",
)
@app_commands.choices(
    role=[
        app_commands.Choice(name="Batter", value="Batter"),
        app_commands.Choice(name="Wicket-Keeper", value="Batter_WK"),
        app_commands.Choice(name="Pace Bowler", value="Bowler_Pace"),
        app_commands.Choice(name="Off-Spin Bowler", value="Bowler_Spin_Off"),
        app_commands.Choice(name="Leg-Spin Bowler", value="Bowler_Spin_Leg"),
        app_commands.Choice(name="Pace All-Rounder", value="All-Rounder_Pace"),
        app_commands.Choice(name="Off-Spin All-Rounder", value="All-Rounder_Spin_Off"),
        app_commands.Choice(name="Leg-Spin All-Rounder", value="All-Rounder_Spin_Leg"),
    ],
    archetype=[
        app_commands.Choice(name="Aggressor", value="Aggressor"),
        app_commands.Choice(name="Anchor", value="Anchor"),
        app_commands.Choice(name="Finisher", value="Finisher"),
        app_commands.Choice(name="Standard", value="Standard"),
        app_commands.Choice(name="Vaibhav (ultra-aggressive)", value="Vaibhav"),
    ],
)
async def srating_slash(interaction: discord.Interaction, player: str = None, bat: int = None, bowl: int = None,
                        role: app_commands.Choice[str] = None, archetype: app_commands.Choice[str] = None, reset: bool = False):
    if interaction.user.id not in OWNER_IDS:
        return await interaction.response.send_message("❌ Owner only.", ephemeral=True)
    if not interaction.guild:
        return await interaction.response.send_message("❌ Use this inside a server.", ephemeral=True)
    sid = str(interaction.guild.id)
    all_p = get_all_players()

    # No player -> list this server's overrides
    if not player:
        srv = get_server_overrides(sid)
        if not srv:
            return await interaction.response.send_message("ℹ️ No rating overrides on this server. Set one with `/srating player:<name> bat:.. bowl:..`.", ephemeral=True)
        base = {p["name"].lower(): p for p in all_p}
        lines = []
        for key, o in sorted(srv.items()):
            g = base.get(key, {})
            parts = []
            for f, lbl in (("bat", "bat"), ("bowl", "bowl"), ("role", "role"), ("archetype", "arch")):
                if f in o:
                    gv = g.get(f, "?")
                    parts.append(f"{lbl} {gv}→**{o[f]}**" if gv != o[f] else f"{lbl} **{o[f]}**")
            lines.append(f"• **{o.get('name', key)}** — {' · '.join(parts)}")
        embed = discord.Embed(title=f"🎚️ Server Rating Overrides — {interaction.guild.name}", description="\n".join(lines), color=discord.Color.teal())
        embed.set_footer(text="Owner-only · applies to all matches on THIS server · global DB unchanged")
        return await interaction.response.send_message(embed=embed)

    # Resolve the player against the global DB
    cur = next((p for p in all_p if p["name"].lower() == player.strip().lower()), None)
    if not cur:
        close = difflib.get_close_matches(player, [p["name"] for p in all_p], n=1, cutoff=0.6)
        cur = next((p for p in all_p if p["name"] == close[0]), None) if close else None
    if not cur:
        return await interaction.response.send_message(f"❌ Player '{player}' not found in the global database.", ephemeral=True)
    name = cur["name"]

    if reset:
        if reset_server_override(sid, name):
            return await interaction.response.send_message(f"✅ Removed the override for **{name}** on this server — back to global (bat {cur['bat']} · bowl {cur['bowl']}).")
        return await interaction.response.send_message(f"ℹ️ **{name}** has no override on this server.", ephemeral=True)

    fields = {}
    if bat is not None:
        if not (0 <= bat <= 99):
            return await interaction.response.send_message("❌ `bat` must be 0-99.", ephemeral=True)
        fields["bat"] = bat
    if bowl is not None:
        if not (0 <= bowl <= 99):
            return await interaction.response.send_message("❌ `bowl` must be 0-99.", ephemeral=True)
        fields["bowl"] = bowl
    if role is not None:
        fields["role"] = role.value
    if archetype is not None:
        fields["archetype"] = archetype.value
    if not fields:
        return await interaction.response.send_message("❌ Provide bat/bowl/role/archetype to set, `reset:True` to clear, or leave **player** blank to list.", ephemeral=True)

    set_server_override(sid, name, fields)
    eff = {**cur, **get_server_overrides(sid).get(name.lower(), {})}
    await interaction.response.send_message(
        f"✅ **{name}** overridden on **this server only**:\n"
        f"🏏 bat **{eff['bat']}** · 🎯 bowl **{eff['bowl']}** · {eff['role']} · {eff['archetype']}\n"
        f"-# Global DB unchanged (bat {cur['bat']} · bowl {cur['bowl']}). Applies to all matches on this server."
    )


_ROLE_OPTIONS = [
    discord.SelectOption(label="Batter",                value="Batter"),
    discord.SelectOption(label="Wicket-Keeper",         value="Batter_WK"),
    discord.SelectOption(label="Pace Bowler",           value="Bowler_Pace"),
    discord.SelectOption(label="Off-Spin Bowler",       value="Bowler_Spin_Off"),
    discord.SelectOption(label="Leg-Spin Bowler",       value="Bowler_Spin_Leg"),
    discord.SelectOption(label="Pace All-Rounder",      value="All-Rounder_Pace"),
    discord.SelectOption(label="Off-Spin All-Rounder",  value="All-Rounder_Spin_Off"),
    discord.SelectOption(label="Leg-Spin All-Rounder",  value="All-Rounder_Spin_Leg"),
]
_ARCH_OPTIONS = [
    discord.SelectOption(label="Aggressor", value="Aggressor"),
    discord.SelectOption(label="Anchor",    value="Anchor"),
    discord.SelectOption(label="Finisher",  value="Finisher"),
    discord.SelectOption(label="Standard",  value="Standard"),
    discord.SelectOption(label="Vaibhav", value="Vaibhav", description="Ultra-aggressive — 200+ SR, high wicket risk"),
]

class AddPlayerModal(discord.ui.Modal, title="Add New Player"):
    p_name = discord.ui.TextInput(label="Player Name", placeholder="e.g. Virat Kohli", max_length=50)
    bat    = discord.ui.TextInput(label="Bat Rating (0–100)", placeholder="e.g. 88", max_length=3)
    bowl   = discord.ui.TextInput(label="Bowl Rating (0–100)", placeholder="e.g. 45", max_length=3)

    async def on_submit(self, interaction: discord.Interaction):
        try:
            bat_v  = int(self.bat.value)
            bowl_v = int(self.bowl.value)
        except ValueError:
            return await interaction.response.send_message("❌ Bat/Bowl must be whole numbers.", ephemeral=True)
        if not (0 <= bat_v <= 100 and 0 <= bowl_v <= 100):
            return await interaction.response.send_message("❌ Bat/Bowl must be 0–100.", ephemeral=True)
        name_v = self.p_name.value.strip()
        view = PlayerRoleView(interaction.user.id, name_v, bat_v, bowl_v, mode="add")
        await interaction.response.send_message(
            f"**{name_v}** — Bat `{bat_v}` | Bowl `{bowl_v}`\nNow pick Role and Archetype:",
            view=view, ephemeral=True
        )

class UpdatePlayerModal(discord.ui.Modal, title="Update Player"):
    p_name = discord.ui.TextInput(label="Player Name", max_length=50)
    bat    = discord.ui.TextInput(label="Bat Rating (0–100)", max_length=3)
    bowl   = discord.ui.TextInput(label="Bowl Rating (0–100)", max_length=3)

    def __init__(self, cur: dict):
        super().__init__()
        self._before    = dict(cur)   # kept whole so the log can show what he WAS
        self._original  = cur["name"]
        self._cur_role  = cur["role"]
        self._cur_arch  = cur["archetype"]
        self.p_name.default = cur["name"]
        self.bat.default    = str(cur["bat"])
        self.bowl.default   = str(cur["bowl"])

    async def on_submit(self, interaction: discord.Interaction):
        try:
            bat_v  = int(self.bat.value)
            bowl_v = int(self.bowl.value)
        except ValueError:
            return await interaction.response.send_message("❌ Bat/Bowl must be whole numbers.", ephemeral=True)
        if not (0 <= bat_v <= 100 and 0 <= bowl_v <= 100):
            return await interaction.response.send_message("❌ Bat/Bowl must be 0–100.", ephemeral=True)
        name_v = self.p_name.value.strip()
        view = PlayerRoleView(interaction.user.id, name_v, bat_v, bowl_v, mode="update",
                              original_name=self._original, before=self._before)
        view._role = self._cur_role
        view._arch = self._cur_arch
        await interaction.response.send_message(
            f"**{name_v}** — Bat `{bat_v}` | Bowl `{bowl_v}`\n"
            f"Change Role/Archetype if needed (current: **{self._cur_role}** | **{self._cur_arch}**):",
            view=view, ephemeral=True
        )

class PlayerRoleView(discord.ui.View):
    def __init__(self, author_id: int, name: str, bat: int, bowl: int, mode: str,
                 original_name: str = None, before: dict = None):
        super().__init__(timeout=120)
        self._author   = author_id
        self._name     = name
        self._bat      = bat
        self._bowl     = bowl
        self._mode     = mode
        self._original = original_name
        self._before   = before or {}
        self._role     = None
        self._arch     = None

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self._author:
            await interaction.response.send_message("Not your form.", ephemeral=True)
            return False
        return True

    @discord.ui.select(placeholder="Select Role…", options=_ROLE_OPTIONS)
    async def role_select(self, interaction: discord.Interaction, select: discord.ui.Select):
        self._role = select.values[0]
        await interaction.response.defer()

    @discord.ui.select(placeholder="Select Archetype…", options=_ARCH_OPTIONS)
    async def arch_select(self, interaction: discord.Interaction, select: discord.ui.Select):
        self._arch = select.values[0]
        await interaction.response.defer()

    @discord.ui.button(label="Confirm →", style=discord.ButtonStyle.success, row=2)
    async def confirm_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not self._role or not self._arch:
            return await interaction.response.send_message("⚠️ Select both Role and Archetype first.", ephemeral=True)
        after = {"name": self._name, "bat": self._bat, "bowl": self._bowl,
                 "role": self._role, "archetype": self._arch}
        if self._mode == "add":
            success = add_player(after)
            if not success:
                return await interaction.response.send_message(f"❌ `{self._name}` already exists in the database!", ephemeral=True)
            await interaction.response.send_message(f"✅ Added **{self._name}** to the database!")
            await log_db_update("Player Added", self._name, interaction.user, f"Bat: {self._bat} | Bowl: {self._bowl}\nRole: {self._role}\nArchetype: {self._arch}")
            await broadcast_player_update(build_player_added_embed(after))
        else:
            all_p = get_all_players()
            if self._name.lower() != self._original.lower() and any(p["name"].lower() == self._name.lower() for p in all_p):
                return await interaction.response.send_message(f"❌ A player named `{self._name}` already exists!", ephemeral=True)
            before = self._before or next((p for p in all_p if p["name"].lower() == self._original.lower()), after)
            update_player(self._original, after)
            await interaction.response.send_message(f"✅ Updated **{self._name}** in the database!")
            await log_db_update("Player Updated", self._name, interaction.user,
                                player_update_details(before, after))
            await broadcast_player_update(build_player_update_embed(before, after))
        self.stop()

@bot.tree.command(name="addplayer", description="[ADMIN] Add a new player to the Cloud DB.")
async def addplayer_slash(interaction: discord.Interaction):
    admins = get_auth_admins()
    if interaction.user.id not in OWNER_IDS and str(interaction.user.id) not in admins:
        return await interaction.response.send_message("❌ Access Denied: Admin only.", ephemeral=True)
    await interaction.response.send_modal(AddPlayerModal())

@bot.tree.command(name="updateplayer", description="[ADMIN] Update an existing player in the Cloud DB.")
async def updateplayer_slash(interaction: discord.Interaction, name: str):
    admins = get_auth_admins()
    if interaction.user.id not in OWNER_IDS and str(interaction.user.id) not in admins:
        return await interaction.response.send_message("❌ Access Denied: Admin only.", ephemeral=True)
    all_p = get_all_players()
    cur = next((p for p in all_p if p["name"].lower() == name.strip().lower()), None)
    if not cur:
        return await interaction.response.send_message(f"❌ `{name}` not found in the database.", ephemeral=True)
    await interaction.response.send_modal(UpdatePlayerModal(cur))

@bot.tree.command(name="my_tier", description="Check your current subscription tier and daily match limits.")
async def my_tier_cmd(interaction: discord.Interaction):
    server_id = str(interaction.guild.id) if interaction.guild else None
    u_tier, u_used, u_server_used, s_tier, s_used = get_tier_status(str(interaction.user.id), server_id)
    
    embed = discord.Embed(title="📊 Subscription Status", color=discord.Color.blue())
    
    # Format User Tier
    if u_tier == "Basic":
        u_limit, u_feat = "1/Day", "T20 & ODI Formats"
    elif u_tier == "Standard":
        u_limit, u_feat = "1/Day", "All Formats"
    elif u_tier == "Single":
        u_limit, u_feat = "1 (Consumable)", "All Formats"
    elif u_tier == "Server Pro":
        u_limit, u_feat = "0/Day", "Unlimited on Premium Servers"
    else:
        u_limit, u_feat = "0/Day", "Basic Access"
        
    u_val = f"**Tier:** {u_tier}\n**Personal Sims:** {u_used} / {u_limit}\n**Access:** {u_feat}"
    
    if u_tier not in ["Server Pro", "Standard"]:
        u_val += f"\n**Premium Server Limits:** {u_server_used} / 7 per day"
        
    embed.add_field(name="👤 Personal Profile", value=u_val, inline=False)
    
    # Format Server Tier
    if server_id:
        if s_tier == "Bronze":
            s_limit, s_feat = "10", "All Formats"
        elif s_tier in ["Silver", "Diamond"]:
            s_limit, s_feat = "Unlimited", "All Formats"
        elif s_tier == "Gold":
            s_limit, s_feat = "0", "Tournament Only"
        else:
            s_limit, s_feat = "0", "No active server tier."
            
        embed.add_field(
            name="🏟️ Server Tier (This Server)", 
            value=f"**Name:** {s_tier}\n**Daily Sims Used:** {s_used} / {s_limit}\n**Access:** {s_feat}", 
            inline=False
        )
        
    await interaction.response.send_message(embed=embed, ephemeral=True)


def _bind_later_names():
    """Called by cricverse/__init__.py once every module has loaded: these
    names are defined in modules later in the load order."""
    global broadcast_player_update, build_player_added_embed, build_player_update_embed, log_db_update, player_update_details
    from cricverse.admin_db import (
        broadcast_player_update, build_player_added_embed, build_player_update_embed,
        log_db_update, player_update_details,
    )
