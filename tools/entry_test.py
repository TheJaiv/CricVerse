"""Checks that the bot module exists once per process.

Render starts the bot with `python bot.py`, so the running file is the module
`__main__`, not `bot`. Code in league/ and core/ does lazy `from bot import X`;
without an alias that import loads a second copy of the whole bot (a second
CricketBot, and empty match registries that live matches never reach).

Run: python3 tools/entry_test.py
"""
import os
import runpy
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.chdir(ROOT)
os.environ.setdefault("CRICVERSE_STATS_LOCAL_ONLY", "1")
os.environ["MONGO_URI"] = ""
os.environ.pop("DISCORD_TOKEN", None)   # the __main__ block then exits without connecting
os.environ.pop("PORT", None)            # and does not start the health server

PASS = FAIL = 0


def ok(cond, label):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  ok   {label}")
    else:
        FAIL += 1
        print(f"  FAIL {label}")


# Run bot.py the way `python bot.py` does: as __main__, from its file path.
saved_main = sys.modules["__main__"]
g = runpy.run_path(os.path.join(ROOT, "bot.py"), run_name="__main__")
sys.modules["__main__"] = saved_main
ok("bot" in sys.modules, "running bot.py as __main__ registers it as `bot` before anything imports it")

import bot  # noqa: E402  (what a lazy `from bot import X` gets)


def running(name):
    """A name as the running bot.py sees it: its own global, or through the
    module __getattr__ that reaches into the cricverse package."""
    return g[name] if name in g else g["__getattr__"](name)


ok(bot.active_games is running("active_games"), "`import bot` gives the running module's active_games")
ok(bot.bot is running("bot"), "`import bot` gives the running CricketBot, not a second one")
from discord.ext import commands as _commands
ok(isinstance(bot.bot, _commands.AutoShardedBot) and bot.bot.shard_count is None,
   "the bot is auto-sharded and lets Discord pick the shard count")
from bot import _match_max_wickets  # noqa: E402
ok(_match_max_wickets is running("_match_max_wickets"), "`from bot import` resolves to the running module")

if FAIL:
    print(f"{PASS} passed, {FAIL} failed")
    sys.exit(1)
print(f"ALL {PASS} CHECKS PASSED")
