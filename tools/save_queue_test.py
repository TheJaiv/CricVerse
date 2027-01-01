"""Tests for core/save_queue.py and the Mongo saves that use it.

    python3 tools/save_queue_test.py
"""
import asyncio
import copy
import os
import sys
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ["MONGO_URI"] = ""

from core.save_queue import CoalescingWriter  # noqa: E402
from core import subscription_manager as SM  # noqa: E402

PASS = FAIL = 0


def ok(cond, label):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  ok   {label}")
    else:
        FAIL += 1
        print(f"  FAIL {label}")


def part_writer():
    print("writer")
    gate = threading.Event()
    seen, active, overlap = [], [0], [False]

    def save(arg):
        active[0] += 1
        if active[0] > 1:
            overlap[0] = True
        gate.wait(2)
        seen.append(arg)
        active[0] -= 1
        return True

    w = CoalescingWriter("t", save)
    ok(w._thread is None, "no thread until the first request")
    w.request(1)
    time.sleep(0.05)                       # save(1) is now running, blocked on the gate
    for i in range(2, 12):
        w.request(i)
    gate.set()
    ok(w.flush(2), "flush returns once everything is written")
    ok(seen == [1, 11], f"requests during a save collapse into one save of the newest ({seen})")
    ok(not overlap[0], "saves never run at the same time")
    first = w._thread
    w.request(12)
    w.flush(2)
    ok(seen[-1] == 12 and w._thread is first, "the same thread serves later saves")

    calls = []

    def flaky():
        calls.append(time.monotonic())
        return len(calls) >= 3

    w = CoalescingWriter("flaky", flaky, retries=2, retry_delay=0.01)
    w.request()
    w.flush(2)
    ok(len(calls) == 3 and w.failures == 0, f"a failed save is retried ({len(calls)} calls)")

    calls.clear()
    w = CoalescingWriter("dead", lambda: calls.append(1) or False, retries=1, retry_delay=0.01)
    w.request()
    w.flush(2)
    ok(len(calls) == 2 and w.failures == 1, "it gives up after the retries and counts the failure")

    def boom():
        raise RuntimeError("dictionary changed size during iteration")

    w = CoalescingWriter("boom", boom, retries=0)
    w.request()
    w.flush(2)
    ok(w.failures == 1 and w._thread.is_alive(), "an exception counts as a failure; the thread lives on")

    n = []
    w = CoalescingWriter("none", lambda: n.append(1), retries=3, retry_delay=0.01)
    w.request()
    w.flush(2)
    ok(n == [1], "None (no database configured) is not retried")

    order = []
    slow = threading.Event()

    def first_fails(arg):
        order.append(arg)
        if arg == "old":
            slow.wait(1)
            return False
        return True

    w = CoalescingWriter("newer", first_fails, retries=3, retry_delay=5)
    w.request("old")
    time.sleep(0.05)
    w.request("new")
    slow.set()
    t0 = time.monotonic()
    w.flush(3)
    ok(order == ["old", "new"] and time.monotonic() - t0 < 2,
       f"a failed save is not retried when newer data is queued ({order})")

    hold = threading.Event()
    w = CoalescingWriter("slow", lambda: hold.wait(2) or True)
    w.request()
    ok(w.flush(0.05) is False, "flush reports a timeout")
    hold.set()
    ok(w.flush(2), "and succeeds once the save ends")


class FakeColl:
    def __init__(self, fail_bulk=0):
        self.docs, self.fail_bulk = {}, fail_bulk

    def bulk_write(self, ops):
        if self.fail_bulk:
            self.fail_bulk -= 1
            raise RuntimeError("network")
        for op in ops:
            self.docs[op._filter["_id"]] = copy.deepcopy(op._doc["$set"])

    def replace_one(self, flt, doc, upsert=False):
        self.docs[flt["_id"]] = copy.deepcopy(doc)


class FakeDB(dict):
    def __getitem__(self, k):
        return self.setdefault(k, FakeColl())


def tbecs_tournament():
    return [{"tournament_type": "tbecs", "server_id": 9, "schedule": [
        {"match_id": 1, "result": {"winner": "A", "scorecard_players": [1, 2], "stats_delta": {"x": 1}}},
        {"match_id": 2, "result": None},
    ]}, {"tournament_type": "league", "server_id": 9, "schedule": []}]


def part_tournament_save():
    print("tournament save")
    db = FakeDB()
    db["tournaments"] = FakeColl(fail_bulk=1)
    SM.MONGO_URI, real_get_db = "mongodb://fake", SM._get_db
    SM._get_db = lambda: db
    SM._tbecs_persisted.clear()
    try:
        snap = tbecs_tournament()
        before = copy.deepcopy(snap)
        first = SM.save_tournament_data_to_bin(snap)
        ok(first is False, "a failed match-doc write fails the save")
        ok(snap == before, "the snapshot is not changed by a save")
        second = SM.save_tournament_data_to_bin(snap)
        docs = db["tournaments"].docs
        ok(second is True and "tbecsmatch_9_1" in docs,
           "retrying with the same snapshot still writes the match's heavy data")
        ok(docs["tbecsmatch_9_1"]["heavy"] == {"scorecard_players": [1, 2], "stats_delta": {"x": 1}},
           "heavy fields go to the match doc")
        sk = docs["tbecs_tournament_data"]["tournaments"][0]["schedule"]
        ok(sk[0]["result"] == {"winner": "A"} and sk[1]["result"] is None,
           "the skeleton keeps the rest of the result and drops the heavy fields")
        ok(len(docs["tournament_data"]["tournaments"]) == 1, "other tournaments are saved as before")
        ok(("9", 1) in SM._tbecs_persisted, "the match is marked persisted")
    finally:
        SM.MONGO_URI, SM._get_db = "", real_get_db
        SM._tbecs_persisted.clear()


def part_async_wrappers():
    print("async wrappers")
    got = []
    real_main, real_t = SM.save_data_to_bin, SM.save_tournament_data_to_bin
    SM.save_data_to_bin = lambda: got.append("main") or True
    SM.save_tournament_data_to_bin = lambda snap, count=None: got.append(snap) or True
    SM.DB_CACHE["tournaments"] = [{"name": "cup"}]
    try:
        SM.async_save_to_bin()
        SM.async_save_tournament_to_bin()
        SM.DB_CACHE["tournaments"][0]["name"] = "changed after the request"
        ok(SM.flush_saves(2), "flush_saves waits for both writers")
        ok("main" in got, "async_save_to_bin goes through the main writer")
        snaps = [g for g in got if g != "main"]
        ok(snaps == [[{"name": "cup"}]], f"the tournament save gets the snapshot taken at request time ({snaps})")
    finally:
        SM.save_data_to_bin, SM.save_tournament_data_to_bin = real_main, real_t


class StoreColl(FakeColl):
    """Also reads, deletes, and can fail or run a hook during a read."""
    fail = False
    during_read = None

    def _check(self):
        if self.fail:
            raise RuntimeError("network")

    def find_one(self, flt):
        self._check()
        doc = copy.deepcopy(self.docs.get(flt["_id"]))
        if self.during_read:
            hook, self.during_read = self.during_read, None
            hook()
        return doc

    def find(self, flt):
        self._check()
        return [copy.deepcopy(d) for d in self.docs.values() if d.get("server_id") == flt["server_id"]]

    def replace_one(self, flt, doc, upsert=False):
        self._check()
        super().replace_one(flt, doc, upsert)

    def update_one(self, flt, change, upsert=False):
        self._check()
        self.docs.setdefault(flt["_id"], {"_id": flt["_id"]}).update(copy.deepcopy(change["$set"]))

    def delete_one(self, flt):
        self._check()
        self.docs.pop(flt["_id"], None)


def part_reload():
    print("reload and unsaved changes")
    db = {"main": StoreColl(), "tournaments": StoreColl()}
    cups = db["tournaments"]
    real_uri, real_get, real_cache = SM.MONGO_URI, SM._get_db, copy.deepcopy(SM.DB_CACHE)
    delays = [(w, w.retry_delay) for w in (SM._MAIN_WRITER, SM._TOURNAMENT_WRITER)]
    for w, _ in delays:
        w.retry_delay = 0.01
    SM.MONGO_URI, SM._get_db = "mongodb://fake", lambda: db
    names = lambda: [t["name"] for t in SM.DB_CACHE["tournaments"]]
    stored = lambda: [t["name"] for t in cups.docs["tournament_data"]["tournaments"]]
    reload = lambda: asyncio.run(SM.reload_from_db())
    try:
        # A start-up read that fails must not let the empty cache replace the database.
        db["main"].docs["cricket_bot_data"] = {"_id": "cricket_bot_data", "players": [{"name": "P"}]}
        cups.docs["tournament_data"] = {"_id": "tournament_data", "tournaments": [{"name": "old", "server_id": 1}]}
        SM.DB_CACHE.update(players=[], tournaments=[])
        db["main"].fail = cups.fail = True
        reload()
        db["main"].fail = cups.fail = False
        SM.async_save_to_bin(); SM.async_save_tournament_to_bin(); SM.flush_saves(5)
        ok(db["main"].docs["cricket_bot_data"]["players"] and stored() == ["old"],
           "nothing is written while the database was never read")
        ok(reload() == [] and names() == ["old"] and SM.database_loaded(), "the next reload fills the cache")

        # A result whose save is still waiting survives a reload.
        SM.DB_CACHE["tournaments"].append({"name": "finished", "server_id": 2})
        SM.async_save_tournament_to_bin()
        ok(reload() == [] and names() == ["old", "finished"] == stored(), "a pending save is written before the reload")

        # Mongo down: the change stays in memory, and is written once it is back.
        SM.DB_CACHE["tournaments"].append({"name": "offline", "server_id": 3})
        cups.fail = True
        SM.async_save_tournament_to_bin()
        problems = reload()
        ok("offline" in names() and problems, "an unsaved change blocks the reload, which says so")
        cups.fail = False
        ok(reload() == [] and "offline" in names() and "offline" in stored(), "it is saved once Mongo is back")

        # A change made while the database is being read.
        def during():
            SM.DB_CACHE["tournaments"].append({"name": "meanwhile", "server_id": 4})
            SM.async_save_tournament_to_bin()
        cups.during_read = during
        ok(reload() == [] and "meanwhile" in names(), "a change during the read is kept")

        # Edits made in the database arrive when nothing is waiting.
        cups.docs["tournament_data"]["tournaments"] = [{"name": "edited", "server_id": 1}]
        ok(reload() == [] and names() == ["edited"], "database edits still arrive")

        # Players seeded while an unseeded bot runs.
        SM.DB_CACHE["players"] = []
        SM.async_save_to_bin(); SM.flush_saves(5)
        ok(db["main"].docs["cricket_bot_data"]["players"] == [{"name": "P"}], "an empty player list never erases a seed")

        # Cancel, replay: the old scorecard may not come back, and nothing blocks the caller.
        cup = tbecs_tournament()[0]
        cup["name"] = "big"
        SM.DB_CACHE["tournaments"] = [cup]
        SM.async_save_tournament_to_bin(); SM.flush_saves(5)
        ok("tbecsmatch_9_1" in cups.docs, "the scorecard is stored")
        cup["schedule"][0]["result"] = None
        SM.tbecs_forget_match(9, 1)
        ok("tbecsmatch_9_1" in cups.docs, "forgetting a match does not touch the database itself")
        SM.async_save_tournament_to_bin()
        cup["schedule"][0]["result"] = {"winner": "B", "scorecard_players": [9]}
        SM.async_save_tournament_to_bin(); SM.flush_saves(5)
        ok(cups.docs["tbecsmatch_9_1"]["heavy"] == {"scorecard_players": [9]}, "a replay stores its own scorecard")
        cup["schedule"][0]["result"] = None
        SM.tbecs_forget_match(9, 1)
        SM.async_save_tournament_to_bin(); SM.flush_saves(5)
        ok("tbecsmatch_9_1" not in cups.docs and not SM._tbecs_forgets, "a cancelled match loses its document")
        result = asyncio.run(SM.save_all_now())
        ok(result == {"main": True, "tournaments": True}, "save_all_now reports success")
    finally:
        SM.MONGO_URI, SM._get_db = real_uri, real_get
        SM.DB_CACHE.clear(); SM.DB_CACHE.update(real_cache)
        for w, d in delays:
            w.retry_delay = d
        for k in SM._loaded:
            SM._loaded[k] = SM._load_failed[k] = False
        SM._tbecs_persisted.clear()


def main():
    part_writer()
    part_tournament_save()
    part_async_wrappers()
    part_reload()
    if FAIL:
        print(f"\n{FAIL} CHECK(S) FAILED, {PASS} passed")
        sys.exit(1)
    print(f"\nALL {PASS} CHECKS PASSED")


if __name__ == "__main__":
    main()
