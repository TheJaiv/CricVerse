"""Career flags, log channel, permission helpers and tier roles."""
import discord
import os
from core.subscription_manager import get_auth_admins, get_tier_status
from core.owners import OWNER_IDS

# Career Mode (LIVE)
# Launched for everyone after the 2026-07-06 hardcore verification pass (see
# tools/career_flow_test.py). Career code still loads defensively: any failure
# here can NEVER crash bot startup. Set env var CAREER_MODE=0 to kill-switch it.
CAREER_MODE_ENABLED = os.environ.get("CAREER_MODE", "1") == "1"
try:
    from career import career_manager as CM
    from career import career_ui
    from career import career_match
    from career.career_manager import load_careers
    _CAREER_OK = True
    # Broadcast GUI: the live card + replay clips. Loaded separately so a Pillow
    # or font problem degrades career mode to the old text embeds instead of
    # taking the whole mode down. CAREER_GUI=0 forces the text embeds back.
    try:
        from career import live as career_live
        from career import drs as career_drs
        from career import condition as career_condition
        from career import season as career_season
        from career import attributes as _career_attrs
        from career import fielding as career_fielding
        from career import clubs as career_clubs
        CAREER_GUI_ENABLED = os.environ.get("CAREER_GUI", "1") == "1"
    except Exception as _gui_err:
        print(f"Career broadcast GUI not loaded ({_gui_err}); using text scoreboards.")
        career_live = None
        career_drs = None
        career_condition = None
        career_season = None
        _career_attrs = None
        career_fielding = None
        career_clubs = None
        CAREER_GUI_ENABLED = False
except Exception as _career_err:
    print(f"Career module not loaded ({_career_err}); Career Mode disabled.")
    CAREER_MODE_ENABLED = False
    _CAREER_OK = False
    career_live = None
    career_drs = None
    career_condition = None
    career_season = None
    _career_attrs = None
    career_fielding = None
    career_clubs = None
    CAREER_GUI_ENABLED = False
    def load_careers():  # no-op fallback
        pass
_log_env = os.environ.get("LOG_CHANNEL_ID")
LOG_CHANNEL_ID = int(_log_env) if _log_env and _log_env.isdigit() else 0

# Career Mode gating helpers
_CAREER_SOON = "🚧 **Career Mode is being rebuilt.** It's admin-only right now — back soon."

# Career Mode is CLOSED to the public while the 2.0 rebuild lands (broadcast GUI,
# DRS, condition, seasons). Admins, authorised admins and Career Beta tier keep
# access so the new work can be tested on the live bot. Set CAREER_PUBLIC=1 to
# reopen it to everyone; CAREER_MODE=0 still kill-switches the whole mode.
CAREER_PUBLIC = os.environ.get("CAREER_PUBLIC", "0") == "1"


def _can_use_career(ctx):
    """True if this user may use Career Mode.

    Order matters: the module has to have loaded, the mode has to be enabled, and
    then either it is public or the user is staff/beta. The final `return False`
    is the point of the gate - it used to be `return True`, which quietly made
    every check above dead code and left the mode open to everyone.
    """
    if not _CAREER_OK or not CAREER_MODE_ENABLED:
        return False
    if CAREER_PUBLIC:
        return True
    try:
        if ctx.author.id in OWNER_IDS:
            return True
        if ctx.guild and ctx.author.guild_permissions.administrator:
            return True
        if str(ctx.author.id) in get_auth_admins():
            return True
        # Career Beta testers get in before the mode reopens.
        sid = str(ctx.guild.id) if ctx.guild else ""
        if get_tier_status(str(ctx.author.id), sid)[0] == "Career Beta":
            return True
    except Exception:
        pass
    return False

def _is_career_staff(ctx):
    """Bot owner or an authorised admin - the people allowed to change OTHER
    players' global career data. Server admins are deliberately not included."""
    try:
        return ctx.author.id in OWNER_IDS or str(ctx.author.id) in get_auth_admins()
    except Exception:
        return False

def _is_premium(ctx):
    """Weekly/monthly perks: bot-granted premium pass, Nitro boosters, paid sub tiers, or owner."""
    try:
        if ctx.author.id in OWNER_IDS:
            return True
        if _CAREER_OK:
            _c = CM.get_career(ctx.author.id)
            if _c and CM.career_is_premium(_c):
                return True
        if getattr(ctx.author, "premium_since", None):
            return True
        u_tier, _, _, _, _ = get_tier_status(str(ctx.author.id), str(ctx.guild.id) if ctx.guild else "")
        if u_tier and u_tier != "Free":
            return True
    except Exception:
        pass
    return False

# Career Mode: tier Discord roles
_TIER_ROLE_PREFIX = "CricVerse"
_TIER_ROLE_COLORS = {
    "Bronze": 0xCD7F32, "Silver": 0xB0BAC7, "Gold": 0xE0B838,
    "Platinum": 0x68D6E2, "Diamond": 0x82AAFF,
}

def _tier_embed_color(tier):
    return discord.Color(_TIER_ROLE_COLORS.get(tier, 0x99AAB5))

def _attr_bar(v, width=12):
    filled = max(0, min(width, int(round(width * v / 99))))
    return "█" * filled + "░" * (width - filled)

async def _sync_tier_role(guild, member, career):
    """Create (if needed) and assign the Discord role for the member's tier, removing
    any other CricVerse tier roles. Returns (role_or_None, note_or_None)."""
    if guild is None or member is None or not _CAREER_OK:
        return None, None
    try:
        me = guild.me
        if me is None or not me.guild_permissions.manage_roles:
            return None, "I don't have the **Manage Roles** permission here."
        tier = career.get("tier", "Bronze")
        want = f"{_TIER_ROLE_PREFIX} {tier}"
        all_names = {f"{_TIER_ROLE_PREFIX} {t[2]}" for t in CM.TIERS}
        role = discord.utils.get(guild.roles, name=want)
        if role is None:
            role = await guild.create_role(
                name=want, colour=discord.Colour(_TIER_ROLE_COLORS.get(tier, 0x99AAB5)),
                hoist=True, mentionable=False, reason="CricVerse career tier role")
        if role >= me.top_role:
            return role, f"Move the **{want}** role below my role so I can assign it."
        to_remove = [r for r in member.roles if r.name in all_names and r.id != role.id]
        if to_remove:
            await member.remove_roles(*to_remove, reason="CricVerse tier change")
        if role not in member.roles:
            await member.add_roles(role, reason="CricVerse tier change")
        return role, None
    except discord.Forbidden:
        return None, "I lack permission (check role hierarchy)."
    except Exception as e:
        print(f"tier role sync error: {e}")
        return None, None
