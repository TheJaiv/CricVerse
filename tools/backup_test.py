"""Tests for core/backup.py (weekly Mongo backup) with an in-memory fake database.

    python3 tools/backup_test.py
"""
import asyncio
import datetime as dt
import gzip
import os
import random
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from bson import ObjectId, json_util  # noqa: E402

from core import backup as BK  # noqa: E402

PASS = FAIL = 0


def ok(cond, label):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  ok   {label}")
    else:
        FAIL += 1
        print(f"  FAIL {label}")


class FakeCollection:
    def __init__(self, docs=None):
        self.docs = list(docs or [])
        self.find_calls = []

    def find(self, flt=None, batch_size=None):
        self.find_calls.append(batch_size)
        return iter(list(self.docs))

    def find_one(self, flt):
        return next((d for d in self.docs if d.get("_id") == flt.get("_id")), None)

    def update_one(self, flt, update, upsert=False):
        doc = self.find_one(flt)
        if doc is None:
            doc = {"_id": flt["_id"]}
            self.docs.append(doc)
        doc.update(update["$set"])


class FakeDB:
    def __init__(self, collections):
        self.collections = {k: FakeCollection(v) for k, v in collections.items()}

    def list_collection_names(self):
        return list(self.collections)

    def __getitem__(self, name):
        return self.collections.setdefault(name, FakeCollection())


def read_jsonl_gz(path):
    with gzip.open(path, "rt", encoding="utf-8") as f:
        return [json_util.loads(line) for line in f if line.strip()]


async def in_thread(fn, *args, **kwargs):
    return await asyncio.to_thread(fn, *args, **kwargs)


def part_schedule():
    print("schedule")
    now = dt.datetime(2026, 11, 14, 12, 0, tzinfo=dt.timezone.utc)
    iso = lambda d: d.isoformat()  # noqa: E731
    ok(BK.backup_due(None, now, 7), "first run is due")
    ok(not BK.backup_due({"last_ok": iso(now - dt.timedelta(days=6))}, now, 7), "6 days after a backup: not due")
    ok(BK.backup_due({"last_ok": iso(now - dt.timedelta(days=7))}, now, 7), "7 days after a backup: due")
    ok(not BK.backup_due(None, now, 0), "0 days turns backups off")
    failed = {"last_ok": iso(now - dt.timedelta(days=8)), "last_try": iso(now - dt.timedelta(hours=2))}
    ok(not BK.backup_due(failed, now, 7), "a failed attempt is not retried within 6 hours")
    failed["last_try"] = iso(now - dt.timedelta(hours=7))
    ok(BK.backup_due(failed, now, 7), "a failed attempt is retried after 6 hours")
    done = {"last_ok": iso(now - dt.timedelta(days=8)), "last_try": iso(now - dt.timedelta(days=8))}
    ok(BK.backup_due(done, now, 7), "a successful try does not block the next one")
    naive = {"last_ok": "2026-11-01T12:00:00"}
    ok(BK.backup_due(naive, now, 7), "timestamps without a zone are read as UTC")
    os.environ["CRICVERSE_BACKUP_DAYS"] = "x"
    ok(BK.interval_days() == 7.0, "a bad CRICVERSE_BACKUP_DAYS falls back to 7")
    os.environ["CRICVERSE_BACKUP_DAYS"] = "0"
    ok(BK.interval_days() == 0.0, "CRICVERSE_BACKUP_DAYS=0 is read")
    os.environ.pop("CRICVERSE_BACKUP_DAYS")


def part_export():
    print("export")
    # pymongo returns naive UTC datetimes (tz_aware=False), and so does the loader
    when = dt.datetime(2026, 1, 2, 3, 4, 5)
    oid = ObjectId()
    careers = [{"_id": str(i), "name": f"p{i}", "joined": when, "ref": oid, "n": i} for i in range(5)]
    db = FakeDB({"careers": careers, "empty": [], "system.views": [{"_id": 1}],
                 "main": [{"_id": "cricket_bot_data", "x": 1}]})
    with tempfile.TemporaryDirectory() as tmp:
        parts = BK.export_collections(db, tmp)
        names = sorted(p.filename for p in parts)
        ok(names == ["careers.jsonl.gz", "main.jsonl.gz"],
           f"one file per non-empty collection, system collections skipped ({names})")
        back = read_jsonl_gz(os.path.join(tmp, "careers.jsonl.gz"))
        ok(back == careers, "documents round-trip with dates and ObjectIds intact")
        ok(all(p.size == os.path.getsize(p.path) for p in parts), "part sizes are recorded")
        ok(db["careers"].find_calls == [200], "documents are streamed in batches")
        ok(parts[0].label == "careers (5)", f"labels name the collection and count ({parts[0].label})")

    rng = random.Random(7)
    big = [{"_id": i, "blob": "".join(rng.choice("abcdefghij0123456789") for _ in range(4000))}
           for i in range(600)]
    db = FakeDB({"tournaments": big})
    limit = 1024 * 1024
    with tempfile.TemporaryDirectory() as tmp:
        parts = BK.export_collections(db, tmp, part_limit=limit)
        ok(len(parts) > 1, f"a large collection is split into parts ({len(parts)})")
        ok(all(p.size <= limit for p in parts), f"every part is under the limit ({[p.size for p in parts]})")
        ok([p.filename for p in parts][:2] == ["tournaments.part1.jsonl.gz", "tournaments.part2.jsonl.gz"],
           "parts are numbered")
        ok(parts[0].label.startswith(f"tournaments part 1/{len(parts)}"), f"part labels ({parts[0].label})")
        joined = [d for p in parts for d in read_jsonl_gz(p.path)]
        ok(joined == big, "the parts together hold every document once, in order")


def part_batches():
    print("batches")
    P = BK.Part
    parts = []
    for i in range(23):
        p = P(f"/x/{i}", "c", i + 1)
        p.size = 100
        parts.append(p)
    groups = BK.batches(parts, part_limit=10_000)
    ok([len(g) for g in groups] == [10, 10, 3], "at most 10 files per message")
    sizes = [5, 5, 5]
    parts = []
    for i, s in enumerate(sizes):
        p = P(f"/y/{i}", "c", i + 1)
        p.size = s
        parts.append(p)
    ok([len(g) for g in BK.batches(parts, part_limit=10)] == [2, 1], "a message stays under the byte limit")
    huge = P("/z", "c", 1)
    huge.size = 50
    ok([len(g) for g in BK.batches([huge, parts[0]], part_limit=10)] == [1, 1], "an oversized file goes alone")


def part_run():
    print("run")
    now = dt.datetime(2026, 11, 14, 12, 0, tzinfo=dt.timezone.utc)
    db = FakeDB({"careers": [{"_id": "1"}], "tournaments": [{"_id": "t"}]})
    sent = []

    async def send(text, parts):
        sent.append((text, [p.filename for p in parts], all(os.path.exists(p.path) for p in parts)))

    summary = asyncio.run(BK.run_backup(db, send, run_in_thread=in_thread, now=now, reason="manual"))
    ok(len(sent) == 1 and sent[0][1] == ["careers.jsonl.gz", "main.jsonl.gz", "tournaments.jsonl.gz"] and sent[0][2],
       f"files are sent while they exist ({sent})")
    ok("Database backup" in sent[0][0] and "manual" in sent[0][0], "the message says what it is")
    state = db["main"].find_one({"_id": BK.STATE_ID})
    ok(state["last_ok"] == now.isoformat() and state["last_try"] == now.isoformat(),
       "success records last_ok")
    ok(summary.startswith("backup sent: 3 files"), f"summary ({summary})")
    ok(not BK.backup_due(state, now + dt.timedelta(days=1), 7), "the next backup is a week away")

    db = FakeDB({"careers": [{"_id": "1"}]})
    paths = []

    async def failing(text, parts):
        paths.extend(p.path for p in parts)
        raise RuntimeError("DMs closed")

    try:
        asyncio.run(BK.run_backup(db, failing, run_in_thread=in_thread, now=now))
        raised = False
    except RuntimeError:
        raised = True
    state = db["main"].find_one({"_id": BK.STATE_ID})
    ok(raised, "a failed send raises to the caller")
    ok("last_ok" not in state and state["last_try"] == now.isoformat(), "a failure records only the attempt")
    ok(paths and not any(os.path.exists(p) for p in paths), "temporary files are removed after a failure")
    ok(not BK.backup_due(state, now + dt.timedelta(hours=1), 7), "and is not retried for 6 hours")

    db = FakeDB({})
    db.list_collection_names = lambda: []  # the state write must not count as data
    summary = asyncio.run(BK.run_backup(db, send, run_in_thread=in_thread, now=now))
    ok("empty" in summary, "an empty database sends nothing")


class FakeTarget:
    def __init__(self, name, log):
        self.name, self.log = name, log

    async def send(self, text, files=None):
        self.log.append((self.name, [f.filename for f in files or []]))


class FakeBot:
    def __init__(self, log):
        self.log = log
        self.channels = {55: FakeTarget("channel55", log)}

    def get_channel(self, cid):
        return self.channels.get(cid)

    async def fetch_channel(self, cid):
        return FakeTarget(f"fetched{cid}", self.log)

    async def fetch_user(self, uid):
        return FakeTarget("owner", self.log)


def part_discord():
    print("discord delivery")
    now = dt.datetime(2026, 11, 14, 12, 0, tzinfo=dt.timezone.utc)
    log = []
    bot = FakeBot(log)
    os.environ.pop("CRICVERSE_BACKUP_CHANNEL_ID", None)
    asyncio.run(BK.backup_to_discord(bot, "manual", db=FakeDB({"careers": [{"_id": "1"}]})))
    ok(log == [("owner", ["careers.jsonl.gz", "main.jsonl.gz"])], f"owner DM by default ({log})")
    log.clear()
    os.environ["CRICVERSE_BACKUP_CHANNEL_ID"] = "55"
    asyncio.run(BK.backup_to_discord(bot, "manual", db=FakeDB({"careers": [{"_id": "1"}]})))
    ok(log and log[0][0] == "channel55", "CRICVERSE_BACKUP_CHANNEL_ID wins")
    os.environ.pop("CRICVERSE_BACKUP_CHANNEL_ID")

    async def overlap():
        db = FakeDB({"careers": [{"_id": "1"}]})
        first = asyncio.create_task(BK.backup_to_discord(bot, db=db))
        await asyncio.sleep(0)
        try:
            await BK.backup_to_discord(bot, db=db)
            second = "ran"
        except RuntimeError as e:
            second = str(e)
        await first
        return second
    BK._lock = None  # a fresh loop per asyncio.run
    ok("already running" in asyncio.run(overlap()), "a second backup while one runs is refused")

    log.clear()
    db = FakeDB({"careers": [{"_id": "1"}]})
    BK._lock = None
    first = asyncio.run(BK.maybe_backup(bot, db=db, now=now))
    again = asyncio.run(BK.maybe_backup(bot, db=db, now=now + dt.timedelta(hours=1)))
    ok(first and again is None and len(log) == 1, "the hourly check backs up once, then waits")

    class Broken(FakeDB):
        def list_collection_names(self):
            raise RuntimeError("mongo down")
    BK._lock = None
    ok(asyncio.run(BK.maybe_backup(bot, db=Broken({}), now=now)) is None, "the hourly check never raises")
    os.environ["CRICVERSE_BACKUP_DAYS"] = "0"
    ok(asyncio.run(BK.maybe_backup(bot, db=FakeDB({"c": [{"_id": 1}]}), now=now)) is None,
       "CRICVERSE_BACKUP_DAYS=0 turns it off")
    os.environ.pop("CRICVERSE_BACKUP_DAYS")


def main():
    part_schedule()
    part_export()
    part_batches()
    part_run()
    part_discord()
    if FAIL:
        print(f"\n{FAIL} CHECK(S) FAILED, {PASS} passed")
        sys.exit(1)
    print(f"\nALL {PASS} CHECKS PASSED")


if __name__ == "__main__":
    main()
