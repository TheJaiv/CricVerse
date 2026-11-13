"""Idle-match reaper limits, channel activity, and who may control a match."""
import time
from league.tournament_manager import get_server_tournament
from core.subscription_manager import get_auth_admins
from core.owners import OWNER_IDS
from cricverse.state import (
    active_drafts, active_games, active_setups, active_test_matches, bot, draft_players,
    draft_tasks, setup_states,
)

                            # or setup object yet, so this is the only record of who is in
                            # it for _may_control_channel to check.

# ---- Idle-match reaper ----
# Abandoned activities (a setup nobody finished, a match nobody kept playing) used to
# sit in the dicts above forever, permanently blocking that channel ("a match or setup
# is already in progress") and never cleaning up. channel_activity records the last time
# each channel did something; reap_idle_matches() force-ends anything that has gone quiet.
MATCH_IDLE_TIMEOUT = 600     # seconds of silence before a match/setup is auto-cancelled
MATCH_MAX_LIFETIME = 5400    # hard ceiling (90 min): kill even a still-"active" activity that
                             # never ends (a runaway sim loop) so it can't hammer the API
                             # forever. Test matches are exempt - they legitimately run long.
channel_activity = {}        # channel_id -> time.monotonic() of last activity
channel_started = {}         # channel_id -> time.monotonic() when the activity began

def _touch_channel(cid) -> None:
    """Mark a channel as active right now, resetting its idle clock."""
    channel_activity[cid] = time.monotonic()

def _active_channel_ids() -> set:
    """Every channel currently running any kind of activity (match/setup/test/draft)."""
    return (set(active_games) | set(active_setups) | set(active_test_matches)
            | set(setup_states) | set(active_drafts) | set(draft_tasks))

def _channel_has_activity(cid) -> bool:
    # Runs on every message, so use cheap short-circuiting membership tests.
    return (cid in active_games or cid in active_setups or cid in active_test_matches
            or cid in setup_states or cid in active_drafts or cid in draft_tasks)

def _channel_link(cid) -> str:
    """Masked link to a channel for the live-matches list (renders inside an embed)."""
    ch = bot.get_channel(cid)
    if ch is None:
        return f"channel `{cid}`"
    guild = getattr(ch, "guild", None)
    if guild is not None:
        return f"[#{ch.name} · {guild.name}](https://discord.com/channels/{guild.id}/{cid})"
    return f"<#{cid}>"

def _describe_match(m) -> str:
    """One-line summary of a running CricketMatch (teams, format, current score)."""
    try:
        t1 = m.team1.get("name", "Team 1"); t2 = m.team2.get("name", "Team 2")
    except Exception:
        t1, t2 = "Team 1", "Team 2"
    label = f"{t1} vs {t2} · {getattr(m, 'format_overs', '?')}ov"
    inn = getattr(m, "current_innings", None)
    if inn is not None:
        try:
            label += f" · {inn.batting_team.get('name', '?')} {inn.total_runs}/{inn.wickets} ({inn.total_balls // 6}.{inn.total_balls % 6})"
        except Exception:
            pass
    if getattr(m, "tournament_server_id", None):
        label = "🏆 " + label
    return label

def _describe_test(m) -> str:
    try:
        return f"{m.team1.get('name', 'Team 1')} vs {m.team2.get('name', 'Team 2')}"
    except Exception:
        return "Test match"

def _channel_busy_msg(cid):
    """Refusal text naming whatever already occupies this channel, or None if it's free.
    Every registry above is keyed by channel_id, so a second launch in the same channel
    would silently overwrite the first - both matches then break (the live views guard on
    `active_games[cid] is my_match` and start refusing every button)."""
    if cid in active_games:
        what = f"a match is in progress — {_describe_match(active_games[cid])}"
    elif cid in active_test_matches:
        what = f"a Test match is in progress — {_describe_test(active_test_matches[cid])}"
    elif cid in active_drafts or cid in draft_tasks:
        what = "a draft is in progress"
    elif cid in active_setups or cid in setup_states:
        what = "a match setup is in progress"
    else:
        return None
    return (f"❌ Can't launch here — {what}.\n"
            f"Finish it first, run `cv endmatch` to force-end it, or launch in another channel.")

# ---- Who may interfere with a running match ----
# endmatch / verbose / over all reach into someone else's live game. Left open, any
# bystander could walk into a tournament final and cancel it or flip it to a verbose sim.
# These resolve the people who actually have a stake in the channel's activity.
CONTROL_DENIED = ("🔒 **Only the players in this match can do that** — plus the tournament's "
                  "managers and the server admins. Ask one of them.")

def _channel_setup_state(cid):
    """The MatchSetupState driving this channel's pre-match setup, if there is one."""
    st = setup_states.get(cid)
    if st is not None:
        return st
    cur = active_setups.get(cid)
    return cur[1] if isinstance(cur, tuple) and len(cur) > 1 else None

def _channel_player_ids(cid) -> set:
    """Discord ids of everyone actually playing whatever is live in this channel."""
    ids = set()
    def _add(*vals):
        for v in vals:
            if v is None:
                continue
            try:
                ids.add(int(v))
            except (TypeError, ValueError):
                pass

    m = active_games.get(cid) or active_test_matches.get(cid)
    if m is not None:
        _add(getattr(m, "p1_id", None), getattr(m, "p2_id", None),
             getattr(m, "manager_id", None), getattr(m, "debut_user_id", None),
             getattr(m, "draft_host_id", None), getattr(m, "draft_opp_id", None))
        # Club matches have no "two players" - every squad member owns their own player.
        for t in (getattr(m, "team1", None), getattr(m, "team2", None)):
            if isinstance(t, dict):
                for p in list(t.get("players", [])) + list(t.get("subs", [])):
                    if isinstance(p, dict):
                        _add(p.get("owner_id"))

    st = _channel_setup_state(cid)
    if st is not None:
        _add(getattr(st, "p1_id", None), getattr(st, "p2_id", None),
             getattr(st, "manager_id", None), getattr(st, "draft_host_id", None),
             getattr(st, "draft_opp_id", None))

    _add(*draft_players.get(cid, ()))
    return ids

def _channel_manager_ids(cid) -> set:
    """Managers of the tournament this channel's match belongs to (empty if it isn't one)."""
    m = active_games.get(cid) or active_test_matches.get(cid)
    sid = getattr(m, "tournament_server_id", None) if m is not None else None
    if sid is None:
        st = _channel_setup_state(cid)
        sid = getattr(st, "tournament_server_id", None) if st is not None else None
    if sid is None:
        return set()
    try:
        tourney = get_server_tournament(str(sid)) or {}
    except Exception:
        return set()
    ids = set()
    for mid in tourney.get("managers", []):
        try:
            ids.add(int(mid))
        except (TypeError, ValueError):
            pass
    return ids

def _may_control_channel(user, cid) -> bool:
    """True if `user` may end or steer the activity running in this channel."""
    uid = getattr(user, "id", user)
    if uid in OWNER_IDS or str(uid) in get_auth_admins():
        return True
    # Server admins count as managers everywhere else in the bot (see the is_mgr checks
    # in the tournament commands), and they're the escape hatch when a match is stuck
    # and its players have left the server.
    if getattr(getattr(user, "guild_permissions", None), "administrator", False):
        return True
    return uid in _channel_player_ids(cid) or uid in _channel_manager_ids(cid)
