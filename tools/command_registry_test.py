"""Checks the bot registers exactly the commands it registered before.

Records every prefix command (with aliases, help text, signature and number
of checks), every slash command and context menu (with options), every event
handler and listener, and every top-level name of the old one-file bot.py.
The split of bot.py into the cricverse package must leave all of this the
same; so must any refactor that is not meant to change commands.

Run:     python3 tools/command_registry_test.py
Record:  python3 tools/command_registry_test.py --update   (after an intended change)
"""
import ast
import asyncio
import difflib
import importlib
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SNAPSHOT = os.path.join(ROOT, "tools", "command_registry.json")
sys.path.insert(0, ROOT)
os.chdir(ROOT)
os.environ.setdefault("CRICVERSE_STATS_LOCAL_ONLY", "1")
os.environ["MONGO_URI"] = ""


def _option(p):
    choices = [str(c.value) for c in (getattr(p, "choices", None) or [])]
    return [p.name, getattr(p.type, "name", str(p.type)), bool(p.required), choices]


def _slash_rows(cmds, guild):
    from discord import app_commands
    rows = []
    for c in cmds:
        if isinstance(c, app_commands.ContextMenu):
            rows.append([guild, "context:" + c.name, c.type.name, []])
        elif isinstance(c, app_commands.Group):
            rows.append([guild, c.qualified_name, c.description, ["group"]])
            rows.extend(_slash_rows(c.commands, guild))
        else:
            rows.append([guild, c.qualified_name, c.description, [_option(p) for p in c.parameters]])
    return rows


def toplevel_names(path):
    """Every name bound at the top level of a source file, imports included."""
    tree = ast.parse(open(path, encoding="utf-8").read())
    names = set()

    def visit(node):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
            return
        if isinstance(node, (ast.Lambda, ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
            return
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            for a in node.names:
                names.add(a.asname or a.name.split(".")[0])
            return
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            names.add(node.id)
        if _is_main_block(node):
            return   # runs only under `python bot.py`; never bound on import
        # `except E as name` unbinds name when the handler ends, so it is not counted.
        for child in ast.iter_child_nodes(node):
            visit(child)

    for stmt in tree.body:
        visit(stmt)
    return names


def _is_main_block(node):
    return (isinstance(node, ast.If) and isinstance(node.test, ast.Compare)
            and isinstance(node.test.left, ast.Name) and node.test.left.id == "__name__")


def snapshot(bot_module):
    """Commands, slash commands and events of a freshly built bot, as plain lists."""
    b = bot_module.bot

    async def add_cogs():
        from league.tournament_manager import TournamentCog
        await b.add_cog(TournamentCog(b))
        if hasattr(bot_module, "PrefixCog"):
            await b.add_cog(bot_module.PrefixCog(b))
        else:
            await importlib.import_module("cricverse.cogs.registry").add_prefix_cogs(b)
            try:
                bridge = importlib.import_module("cricverse.slash_bridge")
            except ImportError:
                bridge = None
            if bridge is not None:  # what setup_hook adds; 1 stands in for the home guild
                bridge.add_slash_mirrors(b, home_guild_id=1)

    asyncio.run(add_cogs())

    prefix = sorted(
        [c.qualified_name, sorted(c.aliases), c.help or "", c.signature, len(c.checks)]
        for c in b.walk_commands()
    )
    slash = _slash_rows(b.tree.get_commands(), "global")
    for guild_id in sorted(getattr(b.tree, "_guild_commands", {})):
        slash += _slash_rows(b.tree.get_commands(guild=_Snowflake(guild_id)), str(guild_id))
    slash.sort()
    events = sorted(k for k in vars(b) if k.startswith("on_"))
    events += sorted(k for k in vars(type(b)) if k.startswith("on_"))
    listeners = {name: len(funcs) for name, funcs in sorted(b.extra_events.items())}
    return {"prefix": prefix, "slash": slash, "events": events, "listeners": listeners}


class _Snowflake:
    def __init__(self, id_):
        self.id = id_


def main(argv):
    import bot as bot_module
    current = snapshot(bot_module)
    old = None
    if os.path.exists(SNAPSHOT):
        with open(SNAPSHOT, encoding="utf-8") as f:
            old = json.load(f)

    if "--update" in argv:
        names = set(old.get("names", [])) if old else set()
        names |= toplevel_names(os.path.join(ROOT, "bot.py"))
        current["names"] = sorted(names)
        with open(SNAPSHOT, "w", encoding="utf-8") as f:
            json.dump(current, f, indent=1, ensure_ascii=False)
            f.write("\n")
        print(f"recorded {SNAPSHOT}")
        return 0

    if old is None:
        print(f"FAIL no snapshot at {SNAPSHOT}; run with --update on the version to compare against")
        return 1

    failed = False
    for key in ("prefix", "slash", "events", "listeners"):
        a = json.dumps(old.get(key), indent=1, ensure_ascii=False).splitlines()
        b = json.dumps(current[key], indent=1, ensure_ascii=False).splitlines()
        if a != b:
            failed = True
            print(f"FAIL {key} changed:")
            for line in list(difflib.unified_diff(a, b, "recorded", "now", lineterm="", n=1))[:80]:
                print("   ", line)
    missing = [n for n in old.get("names", []) if not _reachable(bot_module, n)]
    if missing:
        failed = True
        print(f"FAIL {len(missing)} old top-level names no longer reachable as bot.<name>: {missing[:40]}")
    if failed:
        return 1
    print(f"registry matches ({len(current['prefix'])} prefix, {len(current['slash'])} slash, "
          f"{len(current['events'])} events, {sum(current['listeners'].values())} listeners, "
          f"{len(old.get('names', []))} names)")
    return 0


def _reachable(module, name):
    try:
        getattr(module, name)
        return True
    except AttributeError:
        return False


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
