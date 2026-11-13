"""Club lobby embed and the career leaderboard view."""
import discord
from cricverse.access import CM, _CAREER_OK, career_match


# Career Mode: club-match lobby (Phase 4.1)
def _get_live_lobby(channel_id):
    """Return the channel's lobby, silently dropping it if it expired (30 min, un-started)."""
    if not _CAREER_OK:
        return None
    lobby = career_match.LOBBIES.get(channel_id)
    if lobby and lobby.expired():
        career_match.LOBBIES.pop(channel_id, None)
        return None
    return lobby


def _lobby_embed(lobby, title):
    n = lobby.count()
    e = discord.Embed(
        title=title,
        description=(f"👑 Host: <@{lobby.host_id}>  ·  ⏱️ **{lobby.overs} overs**  ·  "
                     f"👥 **{n}** joined ({lobby.per_side()}-a-side)\n"
                     f"🧢 = captain. Host can `cv swap <a> <b>` to re-order / change captains."),
        color=discord.Color.green() if lobby.is_ready() else discord.Color.orange())

    def fmt(team, start):
        if not team:
            return "*(empty)*"
        rows = []
        for idx, p in enumerate(team):
            cap = " 🧢" if idx == 0 else ""
            bot = " 🤖" if p.get("is_bot") else ""
            rows.append(f"`{start + idx}.` {p['name']} ({p['ovr']}){bot}{cap}")
        return "\n".join(rows)

    e.add_field(name=f"🟢 Team A  ·  {lobby.team_strength(lobby.team_a)} OVR",
                value=fmt(lobby.team_a, 1), inline=True)
    e.add_field(name=f"🔴 Team B  ·  {lobby.team_strength(lobby.team_b)} OVR",
                value=fmt(lobby.team_b, 1 + len(lobby.team_a)), inline=True)

    if lobby.is_ready() and lobby.per_side() >= 2:
        e.set_footer(text="Teams even — host: `cv startmatch` to begin (or `cv swap` to arrange).")
    elif lobby.is_ready():
        e.set_footer(text="Need at least 2 players per side (4 total). Get more to `cv joinmatch`.")
    else:
        e.set_footer(text="Waiting for an even number of players. Join with `cv joinmatch`.")
    return e


# Career leaderboard
_LB_CATS = {
    "ovr":   ("🏆 OVR",        lambda c: (c.get("ovr", 60), c.get("coins", 0))),
    "coins": ("🪙 Coins",      lambda c: c.get("coins", 0)),
    "wins":  ("✅ Club Wins",  lambda c: c.get("club", {}).get("won", 0)),
}

def _build_lb_embed(guild, category, scope, requester_id):
    if not _CAREER_OK:
        return discord.Embed(title="Leaderboard unavailable", color=discord.Color.red())
    careers = [c for c in CM.all_careers() if c.get("debut_done")]
    if scope == "server" and guild:
        careers = [c for c in careers if guild.get_member(int(c["_id"])) is not None]
    label, key = _LB_CATS.get(category, _LB_CATS["ovr"])
    ranked = sorted(careers, key=key, reverse=True)

    e = discord.Embed(title=f"🏏 Career Leaderboard · {label}", color=discord.Color.gold())
    head = f"Scope: **{'This server' if scope == 'server' else 'Global'}**  ·  {len(ranked)} player(s)"
    if not ranked:
        e.description = head + "\n\n*No ranked players yet — `cv start_career` and make your debut!*"
        return e

    medals = ["🥇", "🥈", "🥉"]
    rows = []
    for i, c in enumerate(ranked[:15]):
        rk = medals[i] if i < 3 else f"`#{i+1:<2}`"
        nm = c.get("username", "?")[:16]
        if category == "coins":
            val = f"{c.get('coins', 0):,} 🪙"
        elif category == "wins":
            val = f"{c.get('club', {}).get('won', 0)} W"
        else:
            val = f"OVR {c.get('ovr', 60)} · {c.get('tier', 'Bronze')}"
        mine = " ⬅️ **you**" if c["_id"] == str(requester_id) else ""
        rows.append(f"{rk} **{nm}** — {val}{mine}")
    e.description = head + "\n\n" + "\n".join(rows)

    own = next((i for i, c in enumerate(ranked) if c["_id"] == str(requester_id)), None)
    if own is not None and own >= 15:
        e.set_footer(text=f"Your rank: #{own + 1} of {len(ranked)}")
    return e


class LeaderboardView(discord.ui.View):
    def __init__(self, guild, requester_id, category="ovr", scope="global"):
        super().__init__(timeout=180)
        self.guild = guild
        self.requester = requester_id
        self.category = category
        self.scope = scope

    # NOTE: named _rerender because discord.py's View defines a private _refresh(components)
    # that the gateway calls on every message edit - overriding it breaks the view store.
    async def _rerender(self, interaction):
        await interaction.response.edit_message(
            embed=_build_lb_embed(self.guild, self.category, self.scope, self.requester), view=self)

    @discord.ui.button(label="OVR", style=discord.ButtonStyle.primary, emoji="🏆")
    async def by_ovr(self, interaction, button):
        self.category = "ovr"; await self._rerender(interaction)

    @discord.ui.button(label="Coins", style=discord.ButtonStyle.secondary, emoji="🪙")
    async def by_coins(self, interaction, button):
        self.category = "coins"; await self._rerender(interaction)

    @discord.ui.button(label="Wins", style=discord.ButtonStyle.secondary, emoji="✅")
    async def by_wins(self, interaction, button):
        self.category = "wins"; await self._rerender(interaction)

    @discord.ui.button(label="Server / Global", style=discord.ButtonStyle.success, emoji="🌍")
    async def toggle_scope(self, interaction, button):
        self.scope = "global" if self.scope == "server" else "server"
        await self._rerender(interaction)
