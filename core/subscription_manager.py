import os
import re
import copy
import datetime
import threading
import certifi
from urllib.parse import quote_plus, unquote_plus
from pymongo import MongoClient
from core.save_queue import CoalescingWriter

MONGO_URI = os.environ.get("MONGO_URI")
MONGO_DB  = os.environ.get("MONGO_DB", "cricket_bot")

_client = None
_db     = None

def _encode_mongo_uri(uri: str) -> str:
    """Re-encode username and password in a MongoDB URI to handle special characters (RFC 3986).
    Uses rfind('@') so passwords containing '@' are handled correctly.
    Decodes first to avoid double-encoding if the URI was already partially escaped.
    """
    m = re.match(r'^(mongodb(?:\+srv)?://)(.+)$', uri)
    if not m:
        return uri
    scheme, rest = m.groups()
    at_idx = rest.rfind('@')
    if at_idx == -1:
        return uri
    credentials = rest[:at_idx]       # everything before last @
    host_part   = rest[at_idx + 1:]   # cluster + options
    colon_idx   = credentials.find(':')
    if colon_idx == -1:
        return uri
    user     = unquote_plus(credentials[:colon_idx])
    password = unquote_plus(credentials[colon_idx + 1:])
    return f"{scheme}{quote_plus(user)}:{quote_plus(password)}@{host_part}"

def _get_db():
    global _client, _db
    if _db is None:
        if not MONGO_URI:
            raise RuntimeError("MONGO_URI environment variable is not set.")
        _client = MongoClient(
            _encode_mongo_uri(MONGO_URI),
            tlsAllowInvalidCertificates=True,
            tlsAllowInvalidHostnames=True,
            # 5s, not 30s: every load_* below is a BLOCKING pymongo call, so this
            # value is the worst case the caller is stuck for. At 30s a sleepy M0
            # cluster froze the whole bot long enough to expire every queued Discord
            # interaction (10062 "Unknown interaction" storms).
            serverSelectionTimeoutMS=5000,
            connectTimeoutMS=5000,
            socketTimeoutMS=20000,
        )
        _db = _client[MONGO_DB]
    return _db

DB_CACHE = {
    "players": [],
    "user_subs": [],
    "server_subs": [],
    "auth_admins": [],
    "restricted_channels": [],
    "ratings_channels": [],
    "match_log_channels": {},
    # Public player-update feed channel per server: { server_id: channel_id }
    "player_update_channels": {},
    "tournaments": [],
    "match_counts": {"t20": 0, "odi": 0, "test": 0},
    # Per-server player rating overrides (owner-only, separate from the global `players` DB):
    # { server_id: { "<player name lower>": {"name":.., "bat":.., "bowl":.., "role":.., "archetype":..} } }
    "server_overrides": {},
    # Draft-mode lifetime record per user (PvP wins are the leaderboard; vs-AI kept separate):
    # { user_id: {"name":.., "wins":int, "losses":int, "ai_wins":int, "ai_losses":int} }
    "draft_stats": {},
    # Saved custom XI presets per server (player NAMES - re-resolved against the live DB on load):
    # { server_id: { "<name lower>": {"name": "RCB", "players": ["Virat Kohli", ...]} } }
    "custom_teams": {},
    # TBECS innings-break ads: { server_id: ["ad text 1", "ad text 2", ...] }. Shown at
    # every innings end of a TBECS match (see bot._maybe_send_tbecs_ads). Lives in the main
    # doc (small) - only the heavy TBECS match scorecards are sharded out (see below).
    "tbecs_ads": {},
}

# TBECS per-match sharding
# A TBECS event runs 50 teams, so a full schedule is 1000+ matches, each carrying a
# full 40-player scorecard + stats_delta. Kept inline that would blow Mongo's 16MB
# per-document cap AND force a multi-MB rewrite every innings. So for TBECS only, the
# two heavy per-match fields are sharded into their own documents
# (_id "tbecsmatch_<server>_<match_id>") in the tournaments collection, and the skeleton
# (teams/schedule/standings) is stored light. The in-memory tournament stays COMPLETE
# the split is a Mongo-boundary detail, so nothing downstream (scorecards, cancel_match,
# leaderboards) changes. See load_tournament_data_from_bin / save_tournament_data_to_bin.
_TBECS_HEAVY_FIELDS = ("scorecard_players", "stats_delta")
_tbecs_persisted = set()   # (server_id, match_id) whose heavy match-doc is already in Mongo

# Unsaved-change tracking. Every save request raises `_requested`; a successful save
# raises `_saved` to the count it covered. A reload from Mongo may only replace the cache
# when the two are equal and nothing was requested while it was reading, otherwise it
# would erase results that had not reached the database yet.
_requested = {"main": 0, "tournaments": 0}
_saved = {"main": 0, "tournaments": 0}
_loaded = {"main": False, "tournaments": False}        # a read of the database has worked
_load_failed = {"main": False, "tournaments": False}   # the last read failed
_tournament_save_lock = threading.RLock()
_tbecs_forgets = {}        # (server_id, match_id) -> number of the save that must drop the doc


def tbecs_forget_match(server_id, match_id):
    """Drop a match's sharded scorecard doc so a cancelled/replayed match re-persists
    fresh next save. Called from revert_tournament_match, on the event loop: it only
    makes a note. The next tournament save (requested right after) does the work, in
    order with the other tournament writes."""
    _tbecs_forgets[(str(server_id), match_id)] = _requested["tournaments"] + 1


def _read_main():
    """The main document from Mongo as cache fields, or None when there is none."""
    doc = _get_db()["main"].find_one({"_id": "cricket_bot_data"})
    if not doc:
        return None
    raw_mc = doc.get("match_counts", {})
    out = {k: doc.get(k, type(v)()) for k, v in DB_CACHE.items() if k not in ("tournaments", "match_counts")}
    out["match_counts"] = {k: int(raw_mc.get(k, 0)) for k in ("t20", "odi", "test")}
    return out


def _swap_main(data):
    if data is None:
        print("No main data document found in MongoDB. Keeping the current cache.")
        return
    DB_CACHE.update(data)
    _migrate_custom_teams()  # flatten any legacy per-server teams into one global pool
    print(f"Loaded {len(DB_CACHE['players'])} players & subscriptions from MongoDB!")


def _read_tournaments():
    """(tournaments, keys of the TBECS match docs) from Mongo, or None when there are none."""
    # The Conquest (rating) league and TBECS each live in their OWN document so
    # they never compete with normal tournaments for Mongo's 16MB per-doc cap
    # (the open ladder can accumulate many matches). The in-memory cache stays
    # one unified list - nothing downstream knows about the split.
    coll = _get_db()["tournaments"]
    doc = coll.find_one({"_id": "tournament_data"})
    tours = list(doc.get("tournaments", [])) if doc else []
    rating_doc = coll.find_one({"_id": "rating_tournament_data"})
    rating_tours = list(rating_doc.get("tournaments", [])) if rating_doc else []
    # TBECS lives in its own skeleton doc; its heavy per-match scorecards are sharded
    # into separate tbecsmatch_* docs - reattach them so the in-memory tournament is
    # complete and indistinguishable from any other tournament downstream.
    tbecs_doc = coll.find_one({"_id": "tbecs_tournament_data"})
    tbecs_tours = list(tbecs_doc.get("tournaments", [])) if tbecs_doc else []
    persisted = set()
    for t in tbecs_tours:
        sid = str(t.get("server_id"))
        heavy_by_mid = {}
        for md in coll.find({"server_id": sid}):
            mid = md.get("match_id")
            heavy_by_mid[mid] = md.get("heavy", {})
            persisted.add((sid, mid))
        for m in t.get("schedule", []):
            res = m.get("result")
            if not res:
                continue
            h = heavy_by_mid.get(m.get("match_id"))
            if h:
                res.update(h)
    if not (doc or rating_doc or tbecs_doc):
        return None
    # De-dupe on the boundary: a split-type tournament saved into the main doc by an
    # older bot version must not load twice once it also exists in its own doc.
    split_ids = {(str(t.get("server_id")), t.get("name")) for t in rating_tours + tbecs_tours}
    if split_ids:
        tours = [t for t in tours if (str(t.get("server_id")), t.get("name")) not in split_ids]
    print(f"Read {len(tours)} tournament(s) + {len(rating_tours)} Conquest + {len(tbecs_tours)} TBECS from MongoDB!")
    return tours + rating_tours + tbecs_tours, persisted


def _swap_tournaments(data):
    if data is None:
        print("No tournament document found in MongoDB. Keeping the current cache.")
        return
    DB_CACHE["tournaments"], persisted = data
    _tbecs_persisted.clear()
    _tbecs_persisted.update(persisted)


def _reload_steps(kind):
    """(read, swap, writer) of one document group."""
    return {"main": (_read_main, _swap_main, _MAIN_WRITER),
            "tournaments": (_read_tournaments, _swap_tournaments, _TOURNAMENT_WRITER)}[kind]


def _settle_saves(kind, timeout=20.0):
    """Blocking: write what is waiting. True when every requested change is in Mongo."""
    writer = _reload_steps(kind)[2]
    if not writer.flush(timeout):
        return False
    return _saved[kind] >= _requested[kind]


def _read_for_reload(kind):
    """Blocking half of a reload: (change count, data), or an error text."""
    if not MONGO_URI:
        return "MONGO_URI is missing"
    # A cache that never held the database has nothing worth keeping.
    if _loaded[kind] and not _settle_saves(kind):
        return "changes in memory could not be saved yet"
    count = _requested[kind]
    try:
        return count, _reload_steps(kind)[0]()
    except Exception as e:
        _load_failed[kind] = not _loaded[kind]
        return f"the database could not be read ({e})"


def _finish_reload(kind, got):
    """The other half: swap the cache. Run it on the event loop, where changes are made.
    Returns an error text, or None when the cache now holds the database."""
    if isinstance(got, str):
        print(f"MongoDB reload skipped ({kind}): {got}")
        return got
    count, data = got
    if _loaded[kind] and count != _requested[kind]:
        print(f"MongoDB reload skipped ({kind}): something changed meanwhile")
        return "something changed while the database was being read"
    _reload_steps(kind)[1](data)
    _saved[kind] = _requested[kind]
    _loaded[kind], _load_failed[kind] = True, False
    return None


async def reload_from_db():
    """Refresh the cache without losing unsaved changes. Returns a list of problems."""
    import asyncio
    problems = []
    for kind in ("main", "tournaments"):
        problem = None
        if _loaded[kind] and _saved[kind] < _requested[kind]:       # an earlier save failed
            (async_save_to_bin if kind == "main" else async_save_tournament_to_bin)()
        for _ in range(3):      # a change during the read: write it, then read again
            got = await asyncio.to_thread(_read_for_reload, kind)
            problem = _finish_reload(kind, got)
            if problem is None or isinstance(got, str):
                break
        if problem:
            problems.append(f"{'players and settings' if kind == 'main' else 'tournaments'}: {problem}")
    return problems


async def save_all_now(kinds=("main", "tournaments")):
    """Queue a save of everything and wait for it. {kind: True, False, or None without Mongo}."""
    import asyncio
    if not MONGO_URI:
        return {k: None for k in kinds}
    for kind in kinds:
        (async_save_to_bin if kind == "main" else async_save_tournament_to_bin)()
    return {k: await asyncio.to_thread(_settle_saves, k, 45.0) for k in kinds}


def database_loaded():
    """True once both document groups were read from Mongo (or there is no Mongo)."""
    return not MONGO_URI or all(_loaded.values())


def load_data_from_bin():
    """Blocking load for start-up and scripts. Running code uses reload_from_db()."""
    return _finish_reload("main", _read_for_reload("main"))


def load_tournament_data_from_bin():
    return _finish_reload("tournaments", _read_for_reload("tournaments"))


def _may_write(kind):
    """False while the start-up read has failed: the cache is then empty, and saving it
    would replace the whole database with nothing."""
    if _load_failed[kind]:
        print(f"MongoDB save refused ({kind}): the database was never read, so the cache is incomplete")
        return False
    return True


def save_data_to_bin():
    if not MONGO_URI:
        return None
    if not _may_write("main"):
        return False
    count = _requested["main"]
    try:
        payload = {k: v for k, v in DB_CACHE.items() if k != "tournaments"}
        if payload.get("players"):
            _get_db()["main"].replace_one(
                {"_id": "cricket_bot_data"},
                {"_id": "cricket_bot_data", **payload},
                upsert=True
            )
        else:
            # The bot started before the players were seeded. Leave that field alone, or
            # this save would wipe a seed written since then.
            payload.pop("players", None)
            _get_db()["main"].update_one({"_id": "cricket_bot_data"}, {"$set": payload}, upsert=True)
        _saved["main"] = max(_saved["main"], count)
        print("MongoDB Save OK (main)")
        return True
    except Exception as e:
        print(f"MongoDB Save Error: {e}")
        return False

def save_tournament_data_to_bin(snapshot=None, count=None):
    """`count` is the number of the save request the snapshot belongs to; without it the
    call covers everything asked for so far."""
    if not MONGO_URI:
        return None
    if not _may_write("tournaments"):
        return False
    if count is None:
        count = _requested["tournaments"] + (snapshot is None)
    with _tournament_save_lock:
        ok = _save_tournaments(snapshot, count)
    if ok:
        _saved["tournaments"] = max(_saved["tournaments"], min(count, _requested["tournaments"]))
    return ok


def _save_tournaments(snapshot, count):
    try:
        # Serialize a point-in-time snapshot (taken on the caller's thread) so the
        # background writer never encodes a dict the event loop is mutating mid-save.
        data = snapshot if snapshot is not None else copy.deepcopy(DB_CACHE["tournaments"])
        # Split by league: the Conquest (rating) league and TBECS each get their own
        # document (own 16MB budget) - see load_tournament_data_from_bin. Matched on
        # tournament_type, so this module stays a leaf (no manager imports).
        regular = [t for t in data if t.get("tournament_type") not in ("rating", "tbecs")]
        rating  = [t for t in data if t.get("tournament_type") == "rating"]
        tbecs    = [t for t in data if t.get("tournament_type") == "tbecs"]
        db = _get_db()
        # Cancelled matches this snapshot already knows about: their old scorecard goes, or
        # is overwritten below when the match has been replayed since.
        forget = {k: n for k, n in _tbecs_forgets.items() if n <= count}
        _tbecs_persisted.difference_update(forget)

        # TBECS: shard each completed match's heavy fields (full scorecard + stats_delta)
        # into its own doc, and write the skeleton without them. The skeleton is built
        # from shallow copies, so `data` itself is never changed: a failed save can be
        # retried with the same snapshot and still finds the heavy fields. Only matches
        # not yet persisted are written, so a normal save touches just the one new match.
        new_match_docs = []
        stripped = []
        for t in tbecs:
            sid = str(t.get("server_id"))
            schedule = []
            for m in t.get("schedule", []):
                res = m.get("result")
                if res:
                    mid = m.get("match_id")
                    heavy = {k: res.get(k) for k in _TBECS_HEAVY_FIELDS if res.get(k) is not None}
                    if heavy and (sid, mid) not in _tbecs_persisted:
                        new_match_docs.append({"_id": f"tbecsmatch_{sid}_{mid}",
                                               "server_id": sid, "match_id": mid, "heavy": heavy})
                    if any(k in res for k in _TBECS_HEAVY_FIELDS):
                        # reattached from the match doc on load
                        m = {**m, "result": {k: v for k, v in res.items() if k not in _TBECS_HEAVY_FIELDS}}
                schedule.append(m)
            stripped.append({**t, "schedule": schedule} if "schedule" in t else t)
        tbecs = stripped
        # Persist the heavy match docs BEFORE the skeleton, so the light skeleton is never
        # written ahead of the data it references (a mid-save crash can't orphan a match).
        if new_match_docs:
            from pymongo import UpdateOne
            db["tournaments"].bulk_write(
                [UpdateOne({"_id": d["_id"]}, {"$set": d}, upsert=True) for d in new_match_docs])
            for d in new_match_docs:
                _tbecs_persisted.add((d["server_id"], d["match_id"]))

        db["tournaments"].replace_one(
            {"_id": "tournament_data"},
            {"_id": "tournament_data", "tournaments": regular}, upsert=True)
        db["tournaments"].replace_one(
            {"_id": "rating_tournament_data"},
            {"_id": "rating_tournament_data", "tournaments": rating}, upsert=True)
        db["tournaments"].replace_one(
            {"_id": "tbecs_tournament_data"},
            {"_id": "tbecs_tournament_data", "tournaments": tbecs}, upsert=True)
        for sid, mid in forget:
            if (sid, mid) not in _tbecs_persisted:      # not replayed
                db["tournaments"].delete_one({"_id": f"tbecsmatch_{sid}_{mid}"})
        for key, n in forget.items():
            if _tbecs_forgets.get(key) == n:            # not cancelled again meanwhile
                del _tbecs_forgets[key]
        print(f"MongoDB Save OK (tournaments: {len(regular)} regular / "
              f"{len(rating)} Conquest / {len(tbecs)} TBECS +{len(new_match_docs)} match docs)")
        return True
    except Exception as e:
        print(f"MongoDB Tournament Save Error: {e}")
        return False

# One background writer per document group (core/save_queue.py): saves run one at a
# time and in order, so an older copy can no longer land after a newer one, and a burst
# of requests while a save runs becomes one follow-up save of the newest data.
_MAIN_WRITER = CoalescingWriter("main", lambda: save_data_to_bin())
_TOURNAMENT_WRITER = CoalescingWriter("tournaments", lambda job: _save_job(*job))

def _save_job(count, snapshot):
    ok = save_tournament_data_to_bin(snapshot, count)
    if ok is not False:
        _saved["tournaments"] = max(_saved["tournaments"], count)
    return ok


def async_save_to_bin():
    _requested["main"] += 1
    _MAIN_WRITER.request()

def async_save_tournament_to_bin():
    # Deep-copy on THIS (event-loop) thread to capture a consistent snapshot, then hand
    # the copy to the background writer. Prevents "dict changed size during iteration"
    # when several tournament matches finish near-simultaneously.
    snapshot = copy.deepcopy(DB_CACHE.get("tournaments", []))
    _requested["tournaments"] += 1
    _TOURNAMENT_WRITER.request((_requested["tournaments"], snapshot))

def flush_saves(timeout=20.0):
    """Block until queued saves are written (shutdown). False if time ran out."""
    import time as _time
    end = _time.monotonic() + timeout
    ok = _MAIN_WRITER.flush(timeout)
    return _TOURNAMENT_WRITER.flush(max(0.0, end - _time.monotonic())) and ok

_CMD_DIGEST_ID = "command_sync_state"

def get_command_digest():
    """The app-command signature hash stored at the last successful tree.sync().
    Returns None if unknown (missing doc, or Mongo unreachable) - the caller then
    syncs, which is the safe direction to fail in."""
    try:
        doc = _get_db()["main"].find_one({"_id": _CMD_DIGEST_ID})
    except Exception as e:
        print(f"command digest read failed ({e}) - will sync")
        return None
    return (doc or {}).get("digest")


def set_command_digest(digest):
    try:
        _get_db()["main"].replace_one(
            {"_id": _CMD_DIGEST_ID},
            {"_id": _CMD_DIGEST_ID, "digest": digest,
             "updated": datetime.datetime.now(datetime.timezone.utc).isoformat()},
            upsert=True)
        return True
    except Exception as e:
        print(f"command digest write failed ({e})")
        return False


def get_today_str():
    return datetime.date.today().isoformat()

def reset_daily_quotas():
    today = get_today_str()
    updated = False
    # Auto-expire timed subscriptions (giveaways etc.): any user sub whose `expires`
    # date has passed is dropped here - so a month-long grant removes itself with no
    # manual cleanup. Runs on every get_tier_status/quota check (i.e. whenever the
    # bot is used), so expired rows vanish lazily but reliably.
    before = len(DB_CACHE["user_subs"])
    DB_CACHE["user_subs"] = [u for u in DB_CACHE["user_subs"]
                             if not (u.get("expires") and u["expires"] < today)]
    if len(DB_CACHE["user_subs"]) != before:
        updated = True
    for u in DB_CACHE["user_subs"]:
        if u.get("last_reset") != today:
            u["sims_used"] = 0
            u["server_daily_used"] = 0
            u["last_reset"] = today
            updated = True
    # Auto-expire timed SERVER subs too (same mechanism as user subs).
    _sbefore = len(DB_CACHE["server_subs"])
    DB_CACHE["server_subs"] = [s for s in DB_CACHE["server_subs"]
                               if not (s.get("expires") and s["expires"] < today)]
    if len(DB_CACHE["server_subs"]) != _sbefore:
        updated = True
    for s in DB_CACHE["server_subs"]:
        if s.get("last_reset") != today:
            s["sims_used"] = 0
            s["last_reset"] = today
            updated = True
    if updated:
        async_save_to_bin()

def check_potential_quota(user_id: str, server_id: str, admin_discord_id: str):
    reset_daily_quotas()

    u_row = next((u for u in DB_CACHE["user_subs"] if u["user_id"] == user_id), None)
    u_tier = u_row["tier"] if u_row else "Free"
    u_used = u_row["sims_used"] if u_row else 0
    u_server_used = u_row.get("server_daily_used", 0) if u_row else 0

    if server_id:
        s_row = next((s for s in DB_CACHE["server_subs"] if s["server_id"] == server_id), None)
        if s_row:
            s_tier, s_used = s_row["tier"], s_row["sims_used"]
            if s_tier in ["Silver", "Diamond"]:
                if u_tier in ["Server Pro", "Standard"]: return True, ""
                if u_server_used < 7: return True, ""
                return False, "❌ **Access Denied:** You have hit your 7 matches/day limit on Premium Servers. Contact **frenzy_guy** to upgrade to **Server Pro**!"
            if s_tier == "Bronze" and s_used < 10: return True, ""

    if u_tier in ["Standard", "Basic"] and u_used < 1: return True, ""
    if u_tier == "Single": return True, ""

    return False, "❌ **Access Denied:** You have exhausted your daily limit, or you do not have an active subscription tier. Please contact **frenzy_guy** to gain access or upgrade."

def consume_quota(user_id: str, server_id: str, format_val: str, admin_discord_id: str):
    reset_daily_quotas()

    u_row = next((u for u in DB_CACHE["user_subs"] if u["user_id"] == user_id), None)
    if not u_row:
        u_row = {"user_id": user_id, "tier": "Free", "sims_used": 0, "server_daily_used": 0, "last_reset": get_today_str()}
        DB_CACHE["user_subs"].append(u_row)

    if "server_daily_used" not in u_row:
        u_row["server_daily_used"] = 0

    u_tier = u_row["tier"]
    u_used = u_row["sims_used"]
    u_server_used = u_row["server_daily_used"]

    if server_id:
        s_row = next((s for s in DB_CACHE["server_subs"] if s["server_id"] == server_id), None)
        if s_row:
            s_tier, s_used = s_row["tier"], s_row["sims_used"]
            if s_tier in ["Silver", "Diamond"]:
                if u_tier in ["Server Pro", "Standard"] or u_server_used < 7:
                    s_row["sims_used"] += 1
                    if u_tier not in ["Server Pro", "Standard"]:
                        u_row["server_daily_used"] += 1
                    async_save_to_bin()
                    return True, ""
            elif s_tier == "Bronze" and s_used < 10:
                s_row["sims_used"] += 1
                async_save_to_bin()
                return True, ""

    if u_tier == "Standard" and u_used < 1:
        u_row["sims_used"] += 1
        async_save_to_bin()
        return True, ""
    if u_tier == "Basic" and u_used < 1:
        if format_val not in ["20", "50"]: return False, "❌ **Basic Tier Restriction:** You can only simulate T20 or ODI formats."
        u_row["sims_used"] += 1
        async_save_to_bin()
        return True, ""
    if u_tier == "Single":
        u_row["tier"] = "Free"
        u_row["sims_used"] += 1
        async_save_to_bin()
        return True, ""

    return False, "❌ **Access Denied:** You have exhausted your daily limit, or your tier restricts this format. Please contact **frenzy_guy** to upgrade."

def update_user_tier(user_id: str, tier_value: str, tier_name: str, mention: str, days: int = 0):
    """Assign/remove a user's tier. days>0 -> auto-expires after that many days
    (removed by reset_daily_quotas - no manual cleanup); days<=0 -> permanent."""
    global DB_CACHE
    DB_CACHE["user_subs"] = [u for u in DB_CACHE["user_subs"] if u["user_id"] != user_id]
    if tier_value == "None":
        msg = f"🚫 Removed subscription from {mention}."
    else:
        row = {
            "user_id": user_id,
            "tier": tier_value,
            "sims_used": 0,
            "server_daily_used": 0,
            "last_reset": get_today_str()
        }
        if days and days > 0:
            row["expires"] = (datetime.date.today() + datetime.timedelta(days=days)).isoformat()
            msg = f"✅ Assigned **{tier_name}** tier to {mention} — auto-expires on **{row['expires']}** ({days} days)."
        else:
            msg = f"✅ Assigned **{tier_name}** tier to {mention}."
        DB_CACHE["user_subs"].append(row)
    async_save_to_bin()
    return msg

def bulk_grant_tier(user_ids, tier_value: str, days: int = 0):
    """Grant one tier to many users at once, optionally with an auto-expiry.
    days>0 -> expires that many days from today (auto-removed by reset_daily_quotas);
    days<=0 -> permanent. Existing subs for those users are replaced. Returns
    (granted_count, expires_str_or_None)."""
    global DB_CACHE
    ids = {str(u) for u in user_ids}
    if not ids:
        return 0, None
    expires = None
    if days and days > 0:
        expires = (datetime.date.today() + datetime.timedelta(days=days)).isoformat()
    # Drop any existing sub for these users, then re-add fresh.
    DB_CACHE["user_subs"] = [u for u in DB_CACHE["user_subs"] if u["user_id"] not in ids]
    for uid in ids:
        row = {"user_id": uid, "tier": tier_value, "sims_used": 0,
               "server_daily_used": 0, "last_reset": get_today_str()}
        if expires:
            row["expires"] = expires
        DB_CACHE["user_subs"].append(row)
    async_save_to_bin()
    return len(ids), expires


def list_all_subs():
    """[(kind, id, tier, expires_or_None)] for EVERY active sub - user subs first, then
    server subs, each in cache order. kind is "user" or "server". Free-tier user rows are
    quota-tracking bookkeeping, not subscriptions, so they're skipped. The ordering is the
    index contract for remove_sub_by_index - both must walk the same list."""
    reset_daily_quotas()
    rows = [("user", u["user_id"], u["tier"], u.get("expires"))
            for u in DB_CACHE["user_subs"] if u.get("tier", "Free") != "Free"]
    rows += [("server", s["server_id"], s["tier"], s.get("expires"))
             for s in DB_CACHE["server_subs"]]
    return rows


def remove_subs_by_indexes(indexes):
    """Remove one or more subs by 1-based index. ALL indexes resolve against a single
    list_all_subs() snapshot taken up front, so `1 3 5` means those rows as shown by
    the list command - earlier removals never shift later indexes. Duplicates are
    ignored. Returns (removed_rows, invalid_indexes) where removed_rows are
    (kind, id, tier, expires) tuples in the order given."""
    rows = list_all_subs()
    removed, invalid, seen = [], [], set()
    for idx in indexes:
        if idx in seen:
            continue
        seen.add(idx)
        if 1 <= idx <= len(rows):
            removed.append(rows[idx - 1])
        else:
            invalid.append(idx)
    if removed:
        u_ids = {r[1] for r in removed if r[0] == "user"}
        s_ids = {r[1] for r in removed if r[0] == "server"}
        if u_ids:
            DB_CACHE["user_subs"] = [u for u in DB_CACHE["user_subs"] if u["user_id"] not in u_ids]
        if s_ids:
            DB_CACHE["server_subs"] = [s for s in DB_CACHE["server_subs"] if s["server_id"] not in s_ids]
        async_save_to_bin()
    return removed, invalid


def list_expiring_subs():
    """[(kind, id, tier, expires)] for every timed sub (user + server), soonest first.
    kind is "user" or "server"."""
    rows = [("user", u["user_id"], u["tier"], u["expires"])
            for u in DB_CACHE["user_subs"] if u.get("expires")]
    rows += [("server", s["server_id"], s["tier"], s["expires"])
             for s in DB_CACHE["server_subs"] if s.get("expires")]
    return sorted(rows, key=lambda r: r[3])


def update_server_tier(server_id: str, tier_value: str, tier_name: str, days: int = 0):
    """Assign/remove a server's tier. days>0 -> auto-expires after that many days
    (removed by reset_daily_quotas); days<=0 -> permanent."""
    global DB_CACHE
    DB_CACHE["server_subs"] = [s for s in DB_CACHE["server_subs"] if s["server_id"] != server_id]
    if tier_value == "None":
        msg = f"🚫 Removed subscription from Server ID `{server_id}`."
    else:
        row = {
            "server_id": server_id,
            "tier": tier_value,
            "sims_used": 0,
            "last_reset": get_today_str()
        }
        if days and days > 0:
            row["expires"] = (datetime.date.today() + datetime.timedelta(days=days)).isoformat()
            msg = f"✅ Assigned **{tier_name}** tier to Server `{server_id}` — auto-expires on **{row['expires']}** ({days} days)."
        else:
            msg = f"✅ Assigned **{tier_name}** tier to Server `{server_id}`."
        DB_CACHE["server_subs"].append(row)
    async_save_to_bin()
    return msg

def get_auth_admins():
    return [a["admin_id"] for a in DB_CACHE["auth_admins"]]

# Match counters (stored in DB_CACHE["match_counts"], persisted to MongoDB)

def get_match_counts() -> dict:
    return dict(DB_CACHE["match_counts"])

def increment_match_count(fmt: str) -> int:
    """Increment counter for fmt ('t20'|'odi'|'test'). Returns the NEW count."""
    if fmt not in DB_CACHE["match_counts"]:
        return 0
    DB_CACHE["match_counts"][fmt] += 1
    async_save_to_bin()
    return DB_CACHE["match_counts"][fmt]

def set_match_count(fmt: str, n: int):
    """Set counter for fmt to n. Saves to DB."""
    if fmt in DB_CACHE["match_counts"]:
        DB_CACHE["match_counts"][fmt] = n
        async_save_to_bin()

def toggle_auth_admin(admin_id: str):
    global DB_CACHE
    admins = get_auth_admins()
    if admin_id in admins:
        DB_CACHE["auth_admins"] = [a for a in DB_CACHE["auth_admins"] if a["admin_id"] != admin_id]
        added = False
    else:
        DB_CACHE["auth_admins"].append({"admin_id": admin_id})
        added = True
    async_save_to_bin()
    return added

def get_all_players():
    return DB_CACHE["players"]

# Per-server player rating overrides (owner-only; global `players` DB untouched)
_OVERRIDE_FIELDS = ("bat", "bowl", "role", "archetype")

def get_server_overrides(server_id):
    """All overrides for one server: { '<name lower>': {name, bat?, bowl?, role?, archetype?} }."""
    return DB_CACHE.get("server_overrides", {}).get(str(server_id), {})

def set_server_override(server_id, name, fields):
    """Merge `fields` (any of bat/bowl/role/archetype) into a player's override for this server."""
    sid = str(server_id); key = name.lower()
    srv = DB_CACHE.setdefault("server_overrides", {}).setdefault(sid, {})
    cur = srv.setdefault(key, {"name": name})
    cur.update({k: v for k, v in fields.items() if k in _OVERRIDE_FIELDS})
    cur["name"] = name
    async_save_to_bin()
    return cur

def reset_server_override(server_id, name):
    """Remove a player's override on this server. Returns True if one existed."""
    sid = str(server_id); key = name.lower()
    srv = DB_CACHE.get("server_overrides", {}).get(sid, {})
    if key in srv:
        del srv[key]
        if not srv:
            DB_CACHE["server_overrides"].pop(sid, None)
        async_save_to_bin()
        return True
    return False

def apply_server_overrides(players, server_id):
    """Return players with this server's rating overrides merged in (by name).
    Never mutates the input/global dicts - overridden players are fresh copies.
    Returns the original list unchanged when the server has no overrides (cheap no-op)."""
    if not server_id:
        return players
    srv = DB_CACHE.get("server_overrides", {}).get(str(server_id))
    if not srv:
        return players
    out = []
    for p in players:
        o = srv.get(str(p.get("name", "")).lower())
        if o:
            out.append({**p, **{k: v for k, v in o.items() if k in _OVERRIDE_FIELDS}})
        else:
            out.append(p)
    return out


# Draft-mode lifetime stats (PvP leaderboard; vs-AI kept separate)
def _draft_row(user_id, name=None):
    s = DB_CACHE.setdefault("draft_stats", {})
    r = s.setdefault(str(user_id), {"name": name or str(user_id), "wins": 0, "losses": 0, "ai_wins": 0, "ai_losses": 0})
    if name:
        r["name"] = name
    return r

def record_draft_pvp(winner_id, winner_name, loser_id, loser_name):
    """Record a 1v1 draft result (counts toward the leaderboard)."""
    _draft_row(winner_id, winner_name)["wins"] += 1
    _draft_row(loser_id, loser_name)["losses"] += 1
    async_save_to_bin()

def record_draft_ai(user_id, user_name, won):
    """Record a vs-AI draft result - kept SEPARATE from the PvP leaderboard."""
    r = _draft_row(user_id, user_name)
    r["ai_wins" if won else "ai_losses"] += 1
    async_save_to_bin()

def get_draft_stats():
    return DB_CACHE.get("draft_stats", {})


# Saved custom XI presets (global - usable in every server)
def _migrate_custom_teams():
    """Flatten any legacy per-server custom_teams ({server_id: {name: team}}) into a
    single global namespace ({name: team}). Safe to call repeatedly / on already-flat data."""
    ct = DB_CACHE.get("custom_teams") or {}
    flat = {}
    legacy = False
    for k, v in ct.items():
        if isinstance(v, dict) and "players" in v:
            flat[k] = v                       # already a flat team entry
        elif isinstance(v, dict):
            legacy = True                     # k is a server_id bucket
            for nm, team in v.items():
                flat[nm] = team               # name collisions: last server wins
    DB_CACHE["custom_teams"] = flat
    if legacy:
        async_save_to_bin()

def save_custom_team(name, player_names, impact_names=None, nobowl_names=None):
    """Save a named XI globally as a list of player NAMES (re-resolved live on load).
    `impact_names` are optional impact-player substitutes (used only in impact-mode matches).
    `nobowl_names` are the players marked with the no-bowl 'L' tag - stored so the flag
    survives the save/load round-trip and is re-applied when the team is used."""
    DB_CACHE.setdefault("custom_teams", {})[name.strip().lower()] = {
        "name": name.strip(), "players": list(player_names), "impact": list(impact_names or []),
        "nobowl": list(nobowl_names or []),
    }
    async_save_to_bin()

def _team_key(name):
    """The stored key for a typed team name. Older saves kept the quotes of
    `cv saveteam "Reds"` in the key, so a name is found with or without them."""
    teams = DB_CACHE.get("custom_teams", {})
    key = (name or "").strip().lower()
    bare = key.strip('"\u201c\u201d')
    return next((k for k in (key, bare, f'"{bare}"') if k in teams), bare)

def get_custom_team(name):
    """Return {'name', 'players':[names], 'impact':[names], 'nobowl':[names]} for a
    saved team (case-insensitive), or None. Teams saved before the 'L' fix have no
    'nobowl' key - treat it as empty."""
    if not name:
        return None
    return DB_CACHE.get("custom_teams", {}).get(_team_key(name))

def delete_custom_team(name):
    teams = DB_CACHE.get("custom_teams", {})
    key = _team_key(name)
    if key in teams:
        del teams[key]
        async_save_to_bin()
        return True
    return False

def list_custom_teams():
    return DB_CACHE.get("custom_teams", {})

def add_player(player_dict):
    global DB_CACHE
    if any(p["name"].lower() == player_dict["name"].lower() for p in DB_CACHE["players"]):
        return False
    DB_CACHE["players"].append(player_dict)
    async_save_to_bin()
    return True

def add_players_bulk(players_list):
    global DB_CACHE
    existing_names = {p["name"].lower() for p in DB_CACHE["players"]}
    added = 0
    for p in players_list:
        if p["name"].lower() not in existing_names:
            DB_CACHE["players"].append(p)
            existing_names.add(p["name"].lower())
            added += 1
    if added > 0:
        async_save_to_bin()
    return added

def update_player(old_name, player_dict):
    global DB_CACHE
    DB_CACHE["players"] = [p for p in DB_CACHE["players"] if p["name"].lower() != old_name.lower()]
    DB_CACHE["players"].append(player_dict)
    async_save_to_bin()

def delete_players(names_list):
    global DB_CACHE
    lower_names = [n.lower().strip() for n in names_list]
    initial_len = len(DB_CACHE["players"])
    DB_CACHE["players"] = [p for p in DB_CACHE["players"] if p["name"].lower().strip() not in lower_names]
    deleted_count = initial_len - len(DB_CACHE["players"])
    if deleted_count > 0:
        async_save_to_bin()
    return deleted_count

def clean_duplicate_players():
    global DB_CACHE
    seen = set()
    cleaned = []
    removed_names = []
    for p in DB_CACHE["players"]:
        n = p["name"].lower().strip()
        if n not in seen:
            seen.add(n)
            cleaned.append(p)
        else:
            removed_names.append(p["name"])

    if removed_names:
        DB_CACHE["players"] = cleaned
        async_save_to_bin()
    return removed_names

def get_tier_status(user_id: str, server_id: str):
    reset_daily_quotas()

    u_tier, u_used, u_server_used = "Free", 0, 0
    u_row = next((u for u in DB_CACHE["user_subs"] if u["user_id"] == user_id), None)
    if u_row:
        u_tier = u_row["tier"]
        u_used = u_row["sims_used"]
        u_server_used = u_row.get("server_daily_used", 0)

    s_tier, s_used = "None", 0
    if server_id:
        s_row = next((s for s in DB_CACHE["server_subs"] if s["server_id"] == server_id), None)
        if s_row:
            s_tier = s_row["tier"]
            s_used = s_row["sims_used"]

    return u_tier, u_used, u_server_used, s_tier, s_used

def is_channel_restricted(channel_id: str):
    return channel_id in DB_CACHE.get("restricted_channels", [])

def toggle_restricted_channel(channel_id: str):
    global DB_CACHE
    if "restricted_channels" not in DB_CACHE:
        DB_CACHE["restricted_channels"] = []
    if channel_id in DB_CACHE["restricted_channels"]:
        DB_CACHE["restricted_channels"].remove(channel_id)
        added = False
    else:
        DB_CACHE["restricted_channels"].append(channel_id)
        added = True
    async_save_to_bin()
    return added

def get_match_log_channel(server_id: str):
    return DB_CACHE.get("match_log_channels", {}).get(server_id)

def set_match_log_channel(server_id: str, channel_id: str):
    global DB_CACHE
    if "match_log_channels" not in DB_CACHE:
        DB_CACHE["match_log_channels"] = {}
    DB_CACHE["match_log_channels"][server_id] = channel_id
    async_save_to_bin()

def clear_match_log_channel(server_id: str):
    global DB_CACHE
    if "match_log_channels" not in DB_CACHE:
        DB_CACHE["match_log_channels"] = {}
    DB_CACHE["match_log_channels"].pop(server_id, None)
    async_save_to_bin()


# Public player-update feed: one channel per server, fed by every change to the GLOBAL
# player DB (buffs / nerfs / new players), so a server's members see updates without
# needing the admin log or rating visibility.
def get_player_update_channel(server_id: str):
    return DB_CACHE.get("player_update_channels", {}).get(server_id)

def get_all_player_update_channels():
    """{server_id: channel_id} for every server subscribed to the feed."""
    return dict(DB_CACHE.get("player_update_channels", {}))

def set_player_update_channel(server_id: str, channel_id: str):
    global DB_CACHE
    if "player_update_channels" not in DB_CACHE:
        DB_CACHE["player_update_channels"] = {}
    DB_CACHE["player_update_channels"][server_id] = channel_id
    async_save_to_bin()

def clear_player_update_channel(server_id: str):
    global DB_CACHE
    if "player_update_channels" not in DB_CACHE:
        DB_CACHE["player_update_channels"] = {}
    DB_CACHE["player_update_channels"].pop(server_id, None)
    async_save_to_bin()

def is_ratings_channel(channel_id: str) -> bool:
    return channel_id in DB_CACHE.get("ratings_channels", [])

def toggle_ratings_channel(channel_id: str) -> bool:
    global DB_CACHE
    if "ratings_channels" not in DB_CACHE:
        DB_CACHE["ratings_channels"] = []
    if channel_id in DB_CACHE["ratings_channels"]:
        DB_CACHE["ratings_channels"].remove(channel_id)
        added = False
    else:
        DB_CACHE["ratings_channels"].append(channel_id)
        added = True
    async_save_to_bin()
    return added
