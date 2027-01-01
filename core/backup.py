"""Weekly MongoDB backup, delivered over Discord.

Atlas's free tier keeps no backups, and the bot's host has no persistent disk, so the
bot exports the database itself and sends the files to the owner (a DM by default,
or the channel in CRICVERSE_BACKUP_CHANNEL_ID).

Format: one gzipped JSON Lines file per collection (`<collection>.jsonl.gz`, split
into `<collection>.partN.jsonl.gz` when large), one document per line in MongoDB
Extended JSON, so types such as dates and ObjectIds survive. Restore a file with:

    gunzip -c careers.jsonl.gz | mongoimport --uri "$MONGO_URI" --db cricket_bot \\
        --collection careers --mode upsert

Documents stream from a cursor to a temporary file, so a large collection is never
held in memory. Parts stay under PART_LIMIT bytes, below Discord's 10 MiB upload
limit; a single document larger than that still gets its own part, and its upload
fails with a clear error.

Schedule: the time of the last successful backup is kept in the `main` collection
(`_id: "backup_state"`), so restarts do not reset the week. `backup_due()` decides;
a failed attempt is retried after RETRY_AFTER, not every hour.
"""
from __future__ import annotations

import datetime as _dt
import gzip
import logging
import os
import shutil
import tempfile
from typing import Awaitable, Callable, List, Optional, Sequence

import bson
from bson import json_util
from bson.codec_options import CodecOptions
from bson.raw_bson import RawBSONDocument

log = logging.getLogger("cricverse.backup")

STATE_ID = "backup_state"
STATE_COLLECTION = "main"
PART_LIMIT = 8 * 1024 * 1024          # bytes per file, Discord allows 10 MiB
FILES_PER_MESSAGE = 10                # Discord's attachment limit per message
RETRY_AFTER = _dt.timedelta(hours=6)
_JSON_OPTIONS = json_util.CANONICAL_JSON_OPTIONS
# zlib holds some output back until it is flushed; leave room for it when deciding
# whether the next document still fits in the current part.
_PART_MARGIN = 512 * 1024
# Documents are read as raw BSON. One above this size is turned into JSON piece by piece:
# a 10 MB tournaments document needs about 250 MB as Python objects and JSON text at once.
_WHOLE_LIMIT = 64 * 1024


def _json_chunks(value):
    """The Extended JSON of `value`, as strings of a limited size."""
    if isinstance(value, RawBSONDocument):
        if len(value.raw) <= _WHOLE_LIMIT:
            yield json_util.dumps(bson.decode(value.raw), json_options=_JSON_OPTIONS)
            return
        # A fresh wrapper: the unpacked fields go away with it, not with the parent.
        sep = "{"
        for key, child in RawBSONDocument(value.raw).items():
            yield f"{sep}{json_util.dumps(key)}: "
            yield from _json_chunks(child)
            sep = ", "
        yield "}"
    elif isinstance(value, list):
        sep = "["
        for child in value:
            yield sep
            yield from _json_chunks(child)
            sep = ", "
        yield "]" if value else "[]"
    else:
        yield json_util.dumps(value, json_options=_JSON_OPTIONS)


def _line_size(doc) -> int:
    """Bytes of JSON to expect from a document (an estimate for a large one)."""
    if isinstance(doc, RawBSONDocument) and len(doc.raw) > _WHOLE_LIMIT:
        return 2 * len(doc.raw)
    return sum(len(c.encode("utf-8")) for c in _json_chunks(doc)) + 1


def interval_days() -> float:
    """CRICVERSE_BACKUP_DAYS, default 7. 0 or less turns scheduled backups off."""
    raw = os.environ.get("CRICVERSE_BACKUP_DAYS", "7").strip()
    try:
        return float(raw)
    except ValueError:
        log.warning("CRICVERSE_BACKUP_DAYS=%r is not a number; using 7", raw)
        return 7.0


def _utc(value):
    if value is None:
        return None
    if isinstance(value, str):
        value = _dt.datetime.fromisoformat(value)
    if value.tzinfo is None:
        value = value.replace(tzinfo=_dt.timezone.utc)
    return value


def backup_due(state: Optional[dict], now: _dt.datetime, every_days: float) -> bool:
    """Whether a scheduled backup should run now, given the stored state."""
    if every_days <= 0:
        return False
    state = state or {}
    last_ok = _utc(state.get("last_ok"))
    last_try = _utc(state.get("last_try"))
    if last_try is not None and (last_ok is None or last_try > last_ok) \
            and now - last_try < RETRY_AFTER:
        return False
    return last_ok is None or now - last_ok >= _dt.timedelta(days=every_days)


def read_state(db) -> dict:
    return db[STATE_COLLECTION].find_one({"_id": STATE_ID}) or {}


def write_state(db, **fields) -> None:
    db[STATE_COLLECTION].update_one({"_id": STATE_ID}, {"$set": fields}, upsert=True)


class Part:
    __slots__ = ("path", "collection", "index", "total", "docs", "size")

    def __init__(self, path, collection, index):
        self.path, self.collection, self.index = path, collection, index
        self.total = 1   # parts this collection was split into
        self.docs = 0
        self.size = 0

    @property
    def label(self) -> str:
        part = f" part {self.index}/{self.total}" if self.total > 1 else ""
        return f"{self.collection}{part} ({self.docs})"

    @property
    def filename(self) -> str:
        return os.path.basename(self.path)


def export_collections(db, out_dir: str, part_limit: int = PART_LIMIT,
                       skip: Sequence[str] = ()) -> List[Part]:
    """Write every collection of `db` to gzipped JSON Lines files in `out_dir`.
    Empty collections are skipped. Blocking: run it in a thread."""
    parts: List[Part] = []
    for name in sorted(db.list_collection_names()):
        if name.startswith("system.") or name in skip:
            continue
        coll_parts: List[Part] = []
        raw = gz = None

        def open_part():
            nonlocal raw, gz
            index = len(coll_parts) + 1
            part = Part(os.path.join(out_dir, f"{name}.part{index}.jsonl.gz"), name, index)
            raw = open(part.path, "wb")
            gz = gzip.GzipFile(filename=f"{name}.jsonl", mode="wb", fileobj=raw, mtime=0)
            coll_parts.append(part)

        def close_part():
            nonlocal raw, gz
            gz.close()
            raw.close()
            coll_parts[-1].size = os.path.getsize(coll_parts[-1].path)
            raw = gz = None

        try:
            coll = db[name]
            if hasattr(coll, "with_options"):
                coll = coll.with_options(codec_options=CodecOptions(document_class=RawBSONDocument))
            for doc in coll.find({}, batch_size=200):
                size = _line_size(doc)
                if gz is None:
                    open_part()
                elif coll_parts[-1].docs and raw.tell() + size + _PART_MARGIN > part_limit:
                    close_part()
                    open_part()
                for chunk in _json_chunks(doc):
                    gz.write(chunk.encode("utf-8"))
                gz.write(b"\n")
                coll_parts[-1].docs += 1
        finally:
            if gz is not None:
                close_part()
        for part in coll_parts:
            part.total = len(coll_parts)
        if len(coll_parts) == 1:  # one part: plain name
            only = coll_parts[0]
            plain = os.path.join(out_dir, f"{name}.jsonl.gz")
            os.replace(only.path, plain)
            only.path = plain
        parts.extend(coll_parts)
    return parts


def batches(parts: Sequence[Part], part_limit: int = PART_LIMIT) -> List[List[Part]]:
    """Group files into messages: at most FILES_PER_MESSAGE files and part_limit
    bytes per message (a file larger than that goes alone)."""
    out: List[List[Part]] = []
    current: List[Part] = []
    size = 0
    for part in parts:
        if current and (len(current) >= FILES_PER_MESSAGE or size + part.size > part_limit):
            out.append(current)
            current, size = [], 0
        current.append(part)
        size += part.size
    if current:
        out.append(current)
    return out


Sender = Callable[[str, List[Part]], Awaitable[None]]


async def run_backup(db, send: Sender, *, run_in_thread, reason: str = "scheduled",
                     now: Optional[_dt.datetime] = None, part_limit: int = PART_LIMIT) -> str:
    """Export, send every file with `send(text, parts)`, record the result.
    `run_in_thread(fn, *args)` runs blocking work off the event loop
    (asyncio.to_thread). Returns a one-line summary; raises on failure after
    recording the attempt."""
    now = now or _dt.datetime.now(_dt.timezone.utc)
    await run_in_thread(write_state, db, last_try=now.isoformat())
    tmp = tempfile.mkdtemp(prefix="cricverse-backup-")
    try:
        parts = await run_in_thread(export_collections, db, tmp, part_limit)
        if not parts:
            summary = "backup: the database is empty, nothing sent"
        else:
            groups = batches(parts, part_limit)
            stamp = now.strftime("%Y-%m-%d %H:%M UTC")
            total_docs = sum(p.docs for p in parts)
            total_size = sum(p.size for p in parts)
            for i, group in enumerate(groups, 1):
                listing = ", ".join(p.label for p in group)
                head = (f"🗄️ **Database backup** ({reason}) — {stamp}\n"
                        f"{len({p.collection for p in parts})} collections, {total_docs} documents, "
                        f"{total_size / 1024 / 1024:.1f} MB compressed. Restore: see docs/RENDER.md.\n"
                        if i == 1 else "")
                await send(f"{head}-# message {i}/{len(groups)}: {listing}", group)
            summary = (f"backup sent: {len(parts)} files in {len(groups)} messages, "
                       f"{total_docs} documents, {total_size / 1024 / 1024:.1f} MB")
        await run_in_thread(write_state, db, last_ok=now.isoformat(), last_summary=summary)
        log.info(summary)
        return summary
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# --- Discord delivery ---------------------------------------------------------------

_lock = None  # asyncio.Lock, created on first use (one backup at a time)


def mongo_configured() -> bool:
    return bool(os.environ.get("MONGO_URI", "").strip())


async def _destination(bot):
    """CRICVERSE_BACKUP_CHANNEL_ID when set, otherwise a DM to the owner."""
    raw = os.environ.get("CRICVERSE_BACKUP_CHANNEL_ID", "").strip()
    if raw:
        channel_id = int(raw)
        return bot.get_channel(channel_id) or await bot.fetch_channel(channel_id)
    from core.owners import ADMIN_DISCORD_ID
    return await bot.fetch_user(ADMIN_DISCORD_ID)


async def backup_to_discord(bot, reason: str = "scheduled", *, db=None, part_limit: int = PART_LIMIT) -> str:
    """Export the database and post the files. Raises RuntimeError when a backup is
    already running; other errors propagate after the attempt is recorded."""
    import asyncio
    import discord
    global _lock
    if _lock is None:
        _lock = asyncio.Lock()
    if _lock.locked():
        raise RuntimeError("a backup is already running")
    async with _lock:
        if db is None:
            from core.subscription_manager import _get_db
            db = await asyncio.to_thread(_get_db)
        dest = await _destination(bot)

        async def send(text, parts):
            files = [discord.File(p.path, filename=p.filename) for p in parts]
            try:
                await dest.send(text, files=files)
            finally:
                for f in files:
                    f.close()

        return await run_backup(db, send, run_in_thread=asyncio.to_thread,
                                reason=reason, part_limit=part_limit)


async def maybe_backup(bot, *, db=None, now: Optional[_dt.datetime] = None) -> Optional[str]:
    """The hourly check: back up when one is due. Returns the summary, or None when
    nothing ran. Never raises; failures are logged and reported."""
    import asyncio
    every = interval_days()
    if every <= 0 or (db is None and not mongo_configured()):
        return None
    try:
        if db is None:
            from core.subscription_manager import _get_db
            db = await asyncio.to_thread(_get_db)
        state = await asyncio.to_thread(read_state, db)
        if not backup_due(state, now or _dt.datetime.now(_dt.timezone.utc), every):
            return None
        return await backup_to_discord(bot, "scheduled", db=db)
    except Exception as exc:
        log.error("scheduled backup failed: %r", exc, exc_info=True)
        from core import errors
        errors.report(exc, task="weekly backup")
        return None
