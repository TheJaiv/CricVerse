"""Player update embeds and logging."""
import discord
from core.subscription_manager import get_all_player_update_channels
from cricverse.access import LOG_CHANNEL_ID
from cricverse.state import bot
from cricverse.players import _ROLE_DISPLAY


# ---- Admin database controls ----

_PLAYER_FIELDS = (("name", "Name"), ("bat", "Bat"), ("bowl", "Bowl"),
                  ("role", "Role"), ("archetype", "Arch"))

def player_update_details(before: dict, after: dict) -> str:
    """The admin log body for an edit: every field as `was -> now`, so the previous
    ratings are on the log next to the new ones instead of being lost. Untouched fields
    are printed as a single value so the changes stand out."""
    rows = []
    for key, label in _PLAYER_FIELDS:
        old, new = before.get(key), after.get(key)
        if old == new:
            rows.append(f"{label + ':':<6} {new}")
        elif key in ("bat", "bowl"):
            rows.append(f"{label + ':':<6} {old} -> {new}  ({new - old:+d})")
        else:
            rows.append(f"{label + ':':<6} {old} -> {new}")
    return "\n".join(rows)

def _rating_move(delta: int) -> str:
    """How a rating change is described in the PUBLIC feed - size without the numbers,
    which stay admin-only (see `_can_see_ratings`)."""
    size = abs(delta)
    if size <= 2:
        step = "slight"
    elif size <= 6:
        step = "solid"
    else:
        step = "big"
    return f"{'🔺' if delta > 0 else '🔻'} {step} {'buff' if delta > 0 else 'nerf'}"

# Archetypes ranked defensive -> aggressive. The public feed never names the archetype
# (it's a rating-level detail); it only says which way the player moved on this scale.
_ARCH_AGGRESSION = {"Anchor": 1, "Standard": 2, "Finisher": 3, "Aggressor": 4, "Vaibhav": 5}

def _style_shift(old_arch: str, new_arch: str):
    """'plays more aggressively' / 'more defensively' for the public feed, or None when
    the archetype did not change."""
    if old_arch == new_arch:
        return None
    old_rank = _ARCH_AGGRESSION.get(old_arch)
    new_rank = _ARCH_AGGRESSION.get(new_arch)
    if old_rank is None or new_rank is None or old_rank == new_rank:
        return "🔄 playing style changed"
    if new_rank > old_rank:
        return "🔥 now plays more aggressively"
    return "🛡️ now plays more defensively"

def build_player_update_embed(before: dict, after: dict):
    """Public buff/nerf card, or None when nothing worth announcing changed. Carries NO
    ratings - only the direction and rough size of each move."""
    bat_d = (after.get("bat") or 0) - (before.get("bat") or 0)
    bowl_d = (after.get("bowl") or 0) - (before.get("bowl") or 0)
    lines = []
    if bat_d:
        lines.append(f"**Batting** — {_rating_move(bat_d)}")
    if bowl_d:
        lines.append(f"**Bowling** — {_rating_move(bowl_d)}")
    if before.get("role") != after.get("role"):
        old_r = _ROLE_DISPLAY.get(before.get("role", ""), before.get("role", "—"))
        new_r = _ROLE_DISPLAY.get(after.get("role", ""), after.get("role", "—"))
        lines.append(f"**Role** — {old_r} → {new_r}")
    style = _style_shift(before.get("archetype"), after.get("archetype"))
    if style:
        lines.append(f"**Style** — {style}")
    if before.get("name") != after.get("name"):
        lines.append(f"**Renamed** — {before.get('name')} → {after.get('name')}")
    if not lines:
        return None

    if bat_d + bowl_d > 0:
        title, color = "📈 Player Buff", discord.Color.green()
    elif bat_d + bowl_d < 0:
        title, color = "📉 Player Nerf", discord.Color.red()
    else:
        title, color = "🔄 Player Update", discord.Color.blurple()

    embed = discord.Embed(title=title, color=color,
                          description=f"### 🏏 {after.get('name')}\n" + "\n".join(lines))
    embed.set_footer(text="Player database update")
    embed.timestamp = discord.utils.utcnow()
    return embed

def build_player_added_embed(player: dict):
    """Public card for a brand new player - role only, never the ratings or the archetype."""
    role = _ROLE_DISPLAY.get(player.get("role", ""), player.get("role", "Unknown"))
    embed = discord.Embed(title="🆕 New Player", color=discord.Color.gold(),
                          description=f"### 🏏 {player.get('name')}\n"
                                      f"**Role** — {role}")
    embed.set_footer(text="Player database update")
    embed.timestamp = discord.utils.utcnow()
    return embed

async def broadcast_player_update(embed):
    """Push one public update card to every server that set a player-update channel.
    A server that has since deleted the channel (or revoked perms) is skipped quietly."""
    if embed is None:
        return
    for server_id, channel_id in get_all_player_update_channels().items():
        try:
            channel = bot.get_channel(int(channel_id))
            if channel is None:
                continue
            await channel.send(embed=embed)
        except Exception as e:
            print(f"Player update broadcast failed for server {server_id}: {e}")

async def log_db_update(action: str, player_name: str, user: discord.User, details: str):
    if not LOG_CHANNEL_ID: return
    channel = bot.get_channel(LOG_CHANNEL_ID)
    if channel:
        embed = discord.Embed(title=f"📋 Database Log: {action}", color=discord.Color.brand_green())
        embed.add_field(name="Player", value=player_name, inline=True)
        embed.add_field(name="Admin", value=user.mention, inline=True)
        embed.add_field(name="Details", value=f"```text\n{details}\n```", inline=False)
        embed.timestamp = discord.utils.utcnow()
        try:
            await channel.send(embed=embed)
        except:
            pass
