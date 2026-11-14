"""Splits the one-file bot.py into the cricverse package.

The split is a pure move. Every line of bot.py other than its top-level
imports lands, unchanged, in exactly one generated file. The only lines this
tool writes itself are import lines, the class headers of the prefix-command
cogs, the two rewritten lines listed in DEFAULT_REWRITES and the `__file__`
path fix, the small cogs registry, and the new entry-point bot.py.

How the generated package loads:
  * cricverse/__init__.py holds the old header of bot.py (its imports,
    tune_allocator() and install_font_cache()), then imports every module in
    LOAD_ORDER, which is the order the code had in bot.py.
  * A module imports names from earlier modules at its top, like any module.
  * A name from a later module can only be used inside a function (bot.py
    could not use it any earlier either). Each module that needs such names
    has a generated `_bind_later_names()`; __init__ calls them all once every
    module has loaded. A later name used while a module loads (a decorator,
    base class, default argument, class body or top-level statement) stops
    the split with an error.
  * The new bot.py imports the package, runs the old `__main__` block, and
    has a module `__getattr__` so `import bot; bot.X` still finds every
    top-level name of the old file.

Usage:
    python3 tools/split_bot.py --source PATH [--check]
    python3 tools/split_bot.py --from-commit REV [--check]
    python3 tools/split_bot.py --merge THEIR_BOT_PY --base COMMIT_OR_FILE

With neither option it reads bot.py from SOURCE_COMMIT, the commit the
checked-in package was made from. --check writes nothing and exits 1 if the
files on disk differ from what the split produces.

--merge brings edits someone made to an old one-file bot.py into the package
without losing this branch's changes or edits made to the package by hand:
--base is the bot.py their copy started from. See merge().
"""
import argparse
import ast
import builtins
import os
import re
import subprocess
import sys
import symtable
import tempfile
from bisect import bisect_right
from collections import Counter, defaultdict
from dataclasses import dataclass, field

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# The one-file bot.py the checked-in cricverse package was generated from.
SOURCE_COMMIT = "1c687edfb2af23b74c34106e665aec4c0b1b53ab"

PACKAGE = "cricverse"
MERGED_NAME = "bot.merged.py"   # --merge writes the one-file merge here when it conflicts
COG_CLASS = "PrefixCog"
BIND = "_bind_later_names"
ROOT_EXPR = "os.path.dirname(os.path.abspath(__file__))"
DEFAULT_REWRITES = (
    ("await self.add_cog(PrefixCog(self))", "await add_prefix_cogs(self)"),
)

# Each module starts at the top-level statement that binds its anchor and runs
# until the next anchor. "name#2" means the second statement that binds name.
MODULES = [
    ("cricverse/access.py", "CAREER_MODE_ENABLED",
     "Career flags, log channel, permission helpers and tier roles."),
    ("cricverse/views/lobby.py", "_get_live_lobby",
     "Club lobby embed and the career leaderboard view."),
    ("cricverse/state.py", "_increment_match_count",
     "Match counters, the CricketBot class, the bot instance and live match registries."),
    ("cricverse/guards.py", "MATCH_IDLE_TIMEOUT",
     "Idle-match reaper limits, channel activity, and who may control a match."),
    ("cricverse/lifecycle.py", "auto_sync_db",
     "Background loops, on_ready and interaction tracking."),
    ("cricverse/models/match.py", "_EQUAL_TEMPLATE",
     "Test-player XIs, batter/bowler/innings state, CricketMatch and ClubMatch."),
    ("cricverse/sim.py", "swap_impact_player",
     "Simulation routing and the automatic impact player."),
    ("cricverse/dummy.py", "_DUMMY_RUN",
     "Owner data-farm runs."),
    ("cricverse/render/embeds.py", "render_wicket_summary",
     "Embed scoreboards."),
    ("cricverse/render/scorecard.py", "generate_final_score_image",
     "Final score image, scorecard extraction and storage."),
    ("cricverse/render/emoji.py", "_EMOJI_IMG_CACHE",
     "Emoji image download and cache."),
    ("cricverse/render/themes.py", "generate_t20wc_scorecard",
     "T20 World Cup, ACL and ICA summary cards."),
    ("cricverse/render/full_scorecard.py", "generate_scorecard_from_data",
     "The main scorecard image."),
    ("cricverse/render/ccodi.py", "_ccodi_font",
     "CCODI scorecard."),
    ("cricverse/render/tbecs.py", "_TBECS_SC",
     "TBECS scorecard."),
    ("cricverse/match/flow.py", "_innings_finished",
     "Match progression, the match loops and super overs."),
    ("cricverse/views/over_hub.py", "_insert_next_batter",
     "Over hub and the bowling, batting and DRS views."),
    ("cricverse/career_matches.py", "_DEBUT_OVERS",
     "Debut, scenario and club career matches."),
    ("cricverse/views/setup.py", "active_setups#2",
     "Step-by-step match setup."),
    ("cricverse/listener.py", "on_message",
     "Chat input listener."),
    ("cricverse/slash_match.py", "match_cmd",
     "/match and Test match rendering."),
    ("cricverse/test_match.py", "_test_ia_start_over",
     "Interactive Test matches, /simulatematch and tournament match start."),
    ("cricverse/help.py", "_help_home_embed",
     "Help embeds, the help navigator and /impact_player."),
    ("cricverse/impact.py", "AI_IMPACT_DECIDE_SECS",
     "Over-break impact player offer."),
    ("cricverse/players.py", "_can_see_ratings",
     "Player search, lists, and the add/update player modals."),
    ("cricverse/admin_db.py", "_PLAYER_FIELDS",
     "Player update embeds and logging."),
    ("cricverse/owner.py", "set_user_tier_cmd",
     "Owner slash commands, the help command class, draft view and CSV sync view."),
    ("cricverse/csv_import.py", "_CSV_ROLE_ALIASES",
     "CSV player import parsing."),
    ("cricverse/stats_boards.py", "GS_BOARDS",
     "Global stats boards."),
    ("cricverse/conditions.py", "_COND_WEATHER_EMOJI",
     "Pitch and weather embeds."),
    ("cricverse/views/global_board.py", "GlobalBoardView",
     "Global stats board view."),
]

# class PrefixCog is split into a shared base (every helper method) and these
# cogs, by top-level command method; a group's subcommands follow the group.
# The first cog also gets PrefixCog's __init__ (it binds the help command) and
# every listener, and is added to the bot first.
COGS = [
    ("AdminCog", "cricverse/cogs/admin.py", "Owner and server settings: sync, memory, player database, tiers, channels.", [
        "force_sync", "sync_commands", "memstats", "force_load", "addplayer", "updateplayer",
        "srating", "sratings", "deleteplayer", "cleanduplicates", "dump_cache",
        "restore_tournament", "sync_csv", "importplayers", "set_user_tier", "giveaway_tier",
        "expiring_tiers", "list_subs", "remove_sub", "set_server_tier", "authadmin",
        "toggle_channel_lock", "toggle_ratings_channel_cmd", "set_log_channel_cmd",
        "set_update_channel_cmd",
    ]),
    ("MatchCog", "cricverse/cogs/match.py", "Playing matches.", [
        "match", "verbose", "over_step", "endmatch", "livematches", "testplayer",
        "resume_match_cmd",
    ]),
    ("StatsCog", "cricverse/cogs/stats.py", "Global stats, conditions, match counts, player search and lists.", [
        "globalstats", "conditions", "conditionsreset", "exportstats", "syncstats",
        "importstats", "playerlist", "playerlistcompact", "playerlistratings", "counts",
        "setcount", "searchplayer",
    ]),
    ("DraftCog", "cricverse/cogs/draft.py", "Draft, saved teams, best XI and pitch, dummy runs.", [
        "draft", "saveteam", "teams", "team", "deleteteam", "editteam", "bestpitch", "bestxi",
        "dummyrun",
    ]),
    ("CareerCog", "cricverse/cogs/career.py", "Career mode and the club match lobby.", [
        "start_career", "profile", "leaderboard", "stats", "synctier", "debut", "daily",
        "quests", "scenario", "weekly", "monthly", "balance", "rename", "upgrade",
        "delete_career", "grant_premium", "season_cmd", "play_cmd", "schedule_cmd",
        "chelp_cmd", "clubs_cmd", "sign_cmd", "offers_cmd", "clubseason_cmd", "ladder_cmd",
        "history_cmd", "retire_cmd", "fitness_cmd", "fielding_cmd", "rest_cmd",
        "all_ratings", "create_match", "joinmatch", "leavematch", "lobby_view", "addbot",
        "swap", "cancelmatch", "startmatch",
    ]),
    ("TournamentPrefixCog", "cricverse/cogs/tournament.py", "The tournament command group and squad shortcut.", [
        "squad_shortcut", "tournament",
    ]),
]

_CMD_ATTRS = {"command", "group", "hybrid_command", "hybrid_group"}
_COMPREHENSIONS = {"listcomp", "setcomp", "dictcomp", "genexpr"}
_BUILTINS = set(dir(builtins))


class SplitError(Exception):
    def __init__(self, problems):
        self.problems = list(problems)
        super().__init__("\n".join(self.problems))


@dataclass
class Piece:
    """A statement (or class member) and the lines it carries: the blank and
    comment lines above it, then the statement itself."""
    node: ast.AST
    start: int            # first carried line, 1-based
    end: int              # last line of the statement
    kind: str = "code"    # import | main | code | member
    module: str = ""      # output file path
    reads_now: set = field(default_factory=set)    # globals read while loading
    reads_later: set = field(default_factory=set)  # globals read when called
    member_kind: str = ""  # init | listener | top | sub | base   (members only)
    dropped: bool = False

    @property
    def stmt_start(self):
        return _first_line(self.node)


def _first_line(node):
    return min([node.lineno] + [d.lineno for d in getattr(node, "decorator_list", [])])


def _is_main_block(node):
    return (isinstance(node, ast.If) and isinstance(node.test, ast.Compare)
            and isinstance(node.test.left, ast.Name) and node.test.left.id == "__name__")


def _special(name):
    return name.startswith(".") or (name.startswith("__") and name.endswith("__"))


def _bound_names(node, out):
    """Names a top-level statement binds in the module namespace."""
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        out.add(node.name)
        return out
    if isinstance(node, (ast.Lambda, ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
        return out
    if isinstance(node, (ast.Import, ast.ImportFrom)):
        for a in node.names:
            out.add(a.asname or a.name.split(".")[0])
        return out
    if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
        out.add(node.id)
    if isinstance(node, ast.ExceptHandler) and node.name:
        out.add(node.name)
    for child in ast.iter_child_nodes(node):
        _bound_names(child, out)
    return out


def _enclosing_reads(node, out, bound=frozenset()):
    """Names read in the scope a statement runs in (not inside functions,
    lambdas, class bodies or comprehensions, which symtable covers)."""
    if isinstance(node, ast.Name):
        if isinstance(node.ctx, ast.Load) and node.id not in bound:
            out.add(node.id)
        return out
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
        for d in getattr(node, "decorator_list", []):
            _enclosing_reads(d, out, bound)
        a = node.args
        for d in list(a.defaults) + [k for k in a.kw_defaults if k is not None]:
            _enclosing_reads(d, out, bound)
        if not isinstance(node, ast.Lambda):
            for arg in a.posonlyargs + a.args + a.kwonlyargs + [a.vararg, a.kwarg]:
                if arg is not None and arg.annotation is not None:
                    _enclosing_reads(arg.annotation, out, bound)
            if node.returns is not None:
                _enclosing_reads(node.returns, out, bound)
        return out
    if isinstance(node, ast.ClassDef):
        for d in node.decorator_list + node.bases + [k.value for k in node.keywords]:
            _enclosing_reads(d, out, bound)
        return out
    if isinstance(node, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
        gens = node.generators
        _enclosing_reads(gens[0].iter, out, bound)
        inner = set(bound)
        for g in gens:
            _bound_names(g.target, inner)
        for i, g in enumerate(gens):
            if i:
                _enclosing_reads(g.iter, out, inner)
            for cond in g.ifs:
                _enclosing_reads(cond, out, inner)
        for part in ([node.key, node.value] if isinstance(node, ast.DictComp) else [node.elt]):
            _enclosing_reads(part, out, inner)
        return out
    for child in ast.iter_child_nodes(node):
        _enclosing_reads(child, out, bound)
    return out


def _table_reads(table, runtime, now, later):
    kind = str(table.get_type()).lower()
    if kind.endswith("function") and table.get_name() not in _COMPREHENSIONS:
        runtime = True
    target = later if runtime else now
    for sym in table.get_symbols():
        name = sym.get_name()
        if sym.is_referenced() and sym.is_global() and not _special(name):
            target.add(name)
    for child in table.get_children():
        _table_reads(child, runtime, now, later)


def _attach_tables(pieces, tables, runtime=False):
    """Give each piece the global reads of the scopes (functions, classes,
    lambdas) that start inside its lines."""
    starts = [p.stmt_start for p in pieces]
    for t in tables:
        i = bisect_right(starts, t.get_lineno()) - 1
        if i >= 0 and pieces[i].stmt_start <= t.get_lineno() <= pieces[i].end:
            _table_reads(t, runtime, pieces[i].reads_now, pieces[i].reads_later)


def _dotted(path):
    return path[:-3].replace("/", ".") if path.endswith(".py") else path.replace("/", ".")


def _wrap(prefix, items, suffix="", width=100):
    line = prefix + ", ".join(items) + suffix
    if len(line) <= width:
        return [line]
    out, cur = [prefix.rstrip() + " ("], "    "
    for item in items:
        piece = item + ", "
        if len(cur) + len(piece) > width and cur.strip():
            out.append(cur.rstrip())
            cur = "    "
        cur += piece
    out.append(cur.rstrip())
    out.append(")" + suffix)
    return out


def _alias_text(a):
    return a.name + (f" as {a.asname}" if a.asname else "")


def _import_lines(node, aliases):
    """The original import statement, trimmed to the aliases a module uses."""
    keep = [a for a in node.names if a in aliases]
    if isinstance(node, ast.Import):
        return [f"import {', '.join(_alias_text(a) for a in keep)}"]
    mod = "." * node.level + (node.module or "")
    return _wrap(f"from {mod} import ", [_alias_text(a) for a in keep])


def _is_empty_dict_assign(node, name):
    return (isinstance(node, ast.Assign) and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name) and node.targets[0].id == name
            and isinstance(node.value, ast.Dict) and not node.value.keys)


def _command_decorator(dec, local_names):
    f = dec.func if isinstance(dec, ast.Call) else dec
    if isinstance(f, ast.Attribute):
        if f.attr == "listener":
            return ("listener", None)
        if f.attr in _CMD_ATTRS and isinstance(f.value, ast.Name):
            if f.value.id in local_names:
                return ("sub", f.value.id)
            if f.value.id == "commands":
                return ("top", None)
    return None


def split(source, modules, cogs, package=PACKAGE, rewrites=DEFAULT_REWRITES, notes=None):
    """Returns {output path: file text}. Raises SplitError listing every problem."""
    notes = [] if notes is None else notes
    problems = []
    lines = source.splitlines(keepends=True)
    if lines and not lines[-1].endswith("\n"):
        lines[-1] += "\n"

    # Line rewrites: exact text, exactly once, line count unchanged.
    for old, new in rewrites:
        count = sum(l.count(old) for l in lines)
        if count != 1:
            problems.append(f"rewrite: expected {old!r} exactly once in the source, found {count}")
            continue
        i = next(i for i, l in enumerate(lines) if old in l)
        lines[i] = lines[i].replace(old, new)
    file_uses = sum(l.count("__file__") for l in lines)
    root_uses = sum(l.count(ROOT_EXPR) for l in lines)
    if file_uses != root_uses:
        problems.append(f"__file__ is used {file_uses} times but only {root_uses} as {ROOT_EXPR!r}; "
                        "teach the splitter the other form before splitting")
    if problems:
        raise SplitError(problems)

    text = "".join(lines)
    tree = ast.parse(text)
    table = symtable.symtable(text, "bot.py", "exec")
    nlines = len(lines)

    # ---- top-level pieces -------------------------------------------------
    pieces, prev_end = [], 0
    for node in tree.body:
        if _first_line(node) <= prev_end:
            problems.append(f"line {node.lineno}: two statements share a line; put them on separate lines")
        kind = ("import" if isinstance(node, (ast.Import, ast.ImportFrom))
                else "main" if _is_main_block(node) else "code")
        pieces.append(Piece(node, prev_end + 1, node.end_lineno, kind))
        prev_end = node.end_lineno
    trailing = (prev_end + 1, nlines)

    for p in pieces:
        if p.kind == "import" and any(a.name == "*" for a in p.node.names):
            problems.append(f"line {p.node.lineno}: `import *` cannot be split; name what is imported")

    # ---- which module each piece goes to ---------------------------------
    order = [m[0] for m in modules]
    anchors = []
    for path, anchor, _desc in modules:
        name, _, nth = anchor.partition("#")
        anchors.append((name, int(nth or 1), path))
    occurrences = Counter()
    k, current, cog_piece = 0, None, None
    bound_of = {}
    for p in pieces:
        if p.kind != "code":
            continue
        bound_of[id(p)] = _bound_names(p.node, set())
    for p in pieces:
        if p.kind == "main":
            p.module = "bot.py"
            continue
        if p.kind == "code":
            names = bound_of[id(p)]
            for name in names:
                occurrences[name] += 1
            for j, (name, nth, path) in enumerate(anchors):
                if name in names and occurrences[name] == nth:
                    if j < k:
                        problems.append(f"anchor {name!r} of {path} found out of table order (line {p.node.lineno})")
                    else:
                        # Anchors skipped over are missing; report each once and carry on
                        # from this one, so one missing anchor is one error, not a cascade.
                        for m_name, m_nth, m_path in anchors[k:j]:
                            problems.append(f"anchor {m_name!r}{'#%d' % m_nth if m_nth > 1 else ''} "
                                            f"of {m_path} not found before line {p.node.lineno}")
                        current, k = path, j + 1
            if isinstance(p.node, ast.ClassDef) and p.node.name == COG_CLASS:
                if cogs:
                    current, cog_piece = "cogs", p
        if p.kind == "import":
            p.module = "__init__"
        elif current is None:
            if isinstance(p.node, ast.Expr):
                p.module = "__init__"
            else:
                problems.append(f"line {p.node.lineno}: statement above the first anchor "
                                f"({anchors[0][0] if anchors else '?'}); only imports and calls may stay in the header")
        elif current == "cogs":
            if p is not cog_piece:
                problems.append(f"line {p.node.lineno}: statement after class {COG_CLASS}; "
                                "add a module row for it")
            p.module = "cogs"
        else:
            p.module = current
    for name, nth, path in anchors[k:]:
        problems.append(f"anchor {name!r}{'#%d' % nth if nth > 1 else ''} of {path} not found")
    if cogs and cog_piece is None:
        problems.append(f"class {COG_CLASS} not found")
    if problems:
        raise SplitError(problems)

    # ---- load order -------------------------------------------------------
    cog_dir = os.path.dirname(cogs[0][1]) if cogs else ""
    base_path = f"{cog_dir}/base.py" if cogs else None
    registry_path = f"{cog_dir}/registry.py" if cogs else None
    load = list(order) + ([base_path] + [c[1] for c in cogs] + [registry_path] if cogs else [])
    position = {path: i for i, path in enumerate(load)}
    position["bot.py"] = len(load)
    if len(set(load)) != len(load):
        problems.append("two rows write the same file")

    # ---- names: who defines what -----------------------------------------
    import_of = {}   # name -> (import node, alias)
    for p in pieces:
        if p.kind == "import":
            for a in p.node.names:
                import_of.setdefault(a.asname or a.name.split(".")[0], (p.node, a))
    definer, first_line_of = {}, {}
    for p in pieces:
        if p.kind == "import" or p is cog_piece:
            continue
        names = bound_of.get(id(p)) or (_bound_names(p.node, set()) if p.kind == "main" else set())
        for name in sorted(names):
            if p.kind == "main":
                continue      # bound only when run as __main__; bot.py's own
            if name in import_of:
                problems.append(f"{name!r} is bound by an import (line {import_of[name][0].lineno}) "
                                f"and by a statement (line {p.node.lineno})")
            elif name not in definer:
                definer[name], first_line_of[name] = p.module, p.node.lineno
            elif definer[name] != p.module:
                if _is_empty_dict_assign(p.node, name) and not p.dropped:
                    p.dropped = True
                    notes.append(f"dropped line {p.node.lineno} `{name} = {{}}` in {p.module}: "
                                 f"{name} is already the empty dict from line {first_line_of[name]} "
                                 f"in {definer[name]}, and every module now shares that one")
                else:
                    problems.append(f"{name!r} is bound in {definer[name]} (line {first_line_of[name]}) "
                                    f"and again in {p.module} (line {p.node.lineno})")
    main_bound = set()
    for p in pieces:
        if p.kind == "main":
            _bound_names(p.node, main_bound)
    if cogs:
        if "add_prefix_cogs" in definer or "add_prefix_cogs" in import_of:
            problems.append("'add_prefix_cogs' is used in the source; the splitter generates that name")
        definer["add_prefix_cogs"] = registry_path
        for cls_name, _path, _desc, _names in cogs:
            if cls_name in definer or cls_name in import_of:
                problems.append(f"cog class name {cls_name!r} is already used in the source")
    for reserved in (BIND, "LOAD_ORDER", "_importlib", "_HOMES", "_NAMES"):
        if reserved in definer or reserved in import_of:
            problems.append(f"{reserved!r} is used in the source; the splitter generates that name")
    top_names = {p.split("/")[1].removesuffix(".py") for p in load if p.count("/") >= 1}
    for name in sorted(top_names & set(import_of)):
        problems.append(f"module or folder {package}/{name} would hide the imported name {name!r} "
                        f"on the {package} package; rename the module")

    # ---- reads of each top-level piece -------------------------------------
    for p in pieces:
        _enclosing_reads(p.node, p.reads_now)
    _attach_tables(pieces, table.get_children())

    # ---- class PrefixCog → base + cogs -----------------------------------
    members, cog_members = [], defaultdict(list)
    replaced_lines = set()
    base_header_reads = set()
    cog_gap = ""
    if cog_piece is not None:
        cls = cog_piece.node
        if cls.decorator_list:
            problems.append(f"class {COG_CLASS} has decorators; the splitter does not move them")
        header_end = max([cls.lineno] + [n.end_lineno for n in cls.bases + [k.value for k in cls.keywords]])
        replaced_lines.update(range(cls.lineno, header_end + 1))
        cog_gap = "".join(lines[cog_piece.start - 1:cls.lineno - 1])
        replaced_lines.update(range(cog_piece.start, cls.lineno))
        for n in cls.bases + [k.value for k in cls.keywords]:
            _enclosing_reads(n, base_header_reads)
        base_bases = ", ".join(ast.unparse(b) for b in cls.bases)
        prev = header_end
        for m in cls.body:
            members.append(Piece(m, prev + 1, m.end_lineno, "member"))
            prev = m.end_lineno
        local = set()
        for m in cls.body:
            _bound_names(m, local)
        method_of = {m.node.name: m for m in members if hasattr(m.node, "name")}
        parent_of = {}
        for m in members:
            node = m.node
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                m.member_kind = "base"
                continue
            if node.name == "__init__":
                m.member_kind = "init"
                continue
            m.member_kind = "base"
            for dec in node.decorator_list:
                found = _command_decorator(dec, local)
                if found:
                    m.member_kind = found[0]
                    if found[0] == "sub":
                        parent_of[node.name] = found[1]
                    break
        cog_of_cmd, home = {}, cogs[0][0]
        for cls_name, _path, _desc, names in cogs:
            for n in names:
                if n in cog_of_cmd:
                    problems.append(f"command method {n!r} is in two cog rows ({cog_of_cmd[n]}, {cls_name})")
                cog_of_cmd.setdefault(n, cls_name)
        top_commands = {m.node.name for m in members if m.member_kind == "top"}
        for n in cog_of_cmd:
            if n not in top_commands:
                problems.append(f"cog table lists {n!r}, which is not a top-level command of {COG_CLASS}")
        path_of_cog = {c[0]: c[1] for c in cogs}
        dest = {}
        for m in members:
            name = getattr(m.node, "name", None)
            if m.member_kind in ("init", "listener"):
                dest[id(m)] = home
            elif m.member_kind == "top":
                if name not in cog_of_cmd:
                    problems.append(f"command method {name!r} (line {m.node.lineno}) is in no row of the "
                                    "cog table; add it to the cog it belongs in")
                dest[id(m)] = cog_of_cmd.get(name, home)
            elif m.member_kind == "sub":
                root, seen = name, set()
                while root in parent_of and root not in seen:
                    seen.add(root)
                    root = parent_of[root]
                dest[id(m)] = cog_of_cmd.get(root, home)
            else:
                dest[id(m)] = "base"
        command_dest = {m.node.name: dest[id(m)] for m in members if m.member_kind in ("top", "sub")}

        cls_table = next((t for t in table.get_children()
                          if str(t.get_type()).lower().endswith("class") and t.get_name() == COG_CLASS), None)
        if cls_table is None:
            problems.append(f"no symbol table for class {COG_CLASS}")
        else:
            _attach_tables(members, cls_table.get_children())
        defined_at = {}
        for m in members:
            for n in _bound_names(m.node, set()):
                defined_at.setdefault(n, m)
        for i, m in enumerate(members):
            reads = _enclosing_reads(m.node, set())
            for n in sorted(reads & local):
                owner = defined_at.get(n)
                if owner is None or dest[id(owner)] != dest[id(m)] or members.index(owner) >= i:
                    problems.append(f"{COG_CLASS}.{getattr(m.node, 'name', '?')} (line {m.node.lineno}) uses "
                                    f"class name {n!r} while the class body runs, but {n!r} goes to "
                                    f"{dest[id(owner)] if owner else 'nowhere'} and it goes to {dest[id(m)]}")
            m.reads_now = (m.reads_now | reads) - local
            for node in ast.walk(m.node):
                if (isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name)
                        and node.value.id == "self" and node.attr in command_dest
                        and command_dest[node.attr] != dest[id(m)]):
                    problems.append(f"{COG_CLASS}.{getattr(m.node, 'name', '?')} (line {node.lineno}) uses "
                                    f"self.{node.attr}, a command that goes to {command_dest[node.attr]}, "
                                    f"but it goes to {dest[id(m)]}")
            m.module = base_path if dest[id(m)] == "base" else path_of_cog[dest[id(m)]]
            cog_members[m.module].append(m)
        for cls_name, path, _desc, _names in cogs:
            if not cog_members[path]:
                problems.append(f"cog {cls_name} gets no members")
    if problems:
        raise SplitError(problems)

    # ---- per-module imports -------------------------------------------------
    by_module = defaultdict(list)
    for p in pieces:
        if p is not cog_piece:
            by_module[p.module].append(p)
    for path, ms in cog_members.items():
        by_module[path].extend(ms)

    used_imports = defaultdict(lambda: defaultdict(set))   # module -> import node -> aliases
    early = defaultdict(lambda: defaultdict(set))          # module -> earlier module -> names
    late = defaultdict(lambda: defaultdict(set))           # module -> later module -> names
    undefined = defaultdict(set)

    def need(module, name, now, where):
        if name in import_of:
            node, alias = import_of[name]
            used_imports[module][id(node)].add(alias)
            return
        if module == "bot.py" and name in main_bound:
            return
        home_mod = definer.get(name)
        if home_mod is None:
            if name == COG_CLASS:
                problems.append(f"{where} reads {COG_CLASS}, which no longer exists after the split")
            elif name not in _BUILTINS and not _special(name):
                undefined[name].add(module)
            return
        if home_mod == module:
            return
        if position[home_mod] < position[module]:
            early[module][home_mod].add(name)
        elif now:
            problems.append(f"{where} in {module} uses {name!r} while the module loads, but {name!r} is "
                            f"defined later, in {home_mod}; move the anchor so they share a module")
        else:
            late[module][home_mod].add(name)

    for module, ps in by_module.items():
        if module == "__init__":
            continue
        for p in ps:
            if p.dropped:
                continue
            where = f"line {p.node.lineno}"
            for name in sorted(p.reads_now):
                need(module, name, True, where)
            for name in sorted(p.reads_later):
                need(module, name, False, where)
    if cogs:
        for name in sorted(base_header_reads):
            need(base_path, name, True, f"class {COG_CLASS} header")
    if problems:
        raise SplitError(problems)
    for name, mods in sorted(undefined.items()):
        notes.append(f"{name!r} is read in {', '.join(sorted(mods))} but defined nowhere "
                     "(it was undefined in bot.py too)")

    # ---- text --------------------------------------------------------------
    emitted = Counter()
    for ln in replaced_lines:
        emitted[ln] += 1

    def carry(p, path):
        """The original lines a piece carries, with the __file__ fix for path."""
        stop = p.stmt_start - 1 if p.dropped else p.end
        out = "".join(lines[p.start - 1:stop])
        for ln in range(p.start, p.end + 1):
            emitted[ln] += 1
        depth = path.count("/")
        if depth and ROOT_EXPR in out:
            out = out.replace(ROOT_EXPR, "os.path.dirname(" * depth + ROOT_EXPR + ")" * depth)
        return out

    import_nodes = [p.node for p in pieces if p.kind == "import"]

    def import_block(module, extra=()):
        out = []
        for node in import_nodes:
            aliases = used_imports[module].get(id(node))
            if aliases:
                out += _import_lines(node, aliases)
        for other in load:
            names = early[module].get(other)
            if names:
                out += _wrap(f"from {_dotted(other)} import ", sorted(names))
        out += list(extra)
        return "".join(l + "\n" for l in out)

    def bind_block(module):
        if not late[module]:
            return ""
        names = sorted(n for ns in late[module].values() for n in ns)
        out = ["", "", f"def {BIND}():",
               f'    """Called by {package}/__init__.py once every module has loaded: these',
               '    names are defined in modules later in the load order."""']
        out += ["    " + l for l in _wrap("global ", names, width=96)] if len(", ".join(names)) < 90 else \
            ["    global " + ", ".join(names[i:i + 6]) for i in range(0, len(names), 6)]
        for other in load:
            ns = late[module].get(other)
            if ns:
                out += ["    " + l for l in _wrap(f"from {_dotted(other)} import ", sorted(ns), width=96)]
        return "\n".join(out) + "\n"

    files = {}
    descriptions = {m[0]: m[2] for m in modules}
    for c in cogs:
        descriptions[c[1]] = c[2]

    for path in order:
        body = "".join(carry(p, path) for p in by_module[path])
        files[path] = f'"""{descriptions[path]}"""\n' + import_block(path) + "\n" + body + bind_block(path)

    if cogs:
        base_body = "".join(carry(m, base_path) for m in cog_members[base_path])
        files[base_path] = (
            f'"""Shared helpers of the prefix-command cogs (the non-command part of the old {COG_CLASS})."""\n'
            + import_block(base_path) + "\n" + cog_gap.lstrip("\n")
            + f"class {COG_CLASS}Base({base_bases}):\n" + base_body
            + "\n    def __init__(self, bot):  # generated; the first cog keeps the original __init__\n"
            + "        self.bot = bot\n" + bind_block(base_path))
        for cls_name, path, desc, _names in cogs:
            early[path][base_path].add(f"{COG_CLASS}Base")
            body = "".join(carry(m, path) for m in cog_members[path])
            files[path] = (f'"""{desc}"""\n' + import_block(path) + "\n\n"
                           + f"class {cls_name}({COG_CLASS}Base):\n" + body + bind_block(path))
        for cls_name, path, _desc, _names in cogs:
            early[registry_path][path].add(cls_name)
        adds = "".join(f"    await bot.add_cog({c[0]}(bot))\n" for c in cogs)
        files[registry_path] = (
            '"""Adds the prefix-command cogs to the bot."""\n' + import_block(registry_path) + "\n\n"
            + "async def add_prefix_cogs(bot):\n"
            + f'    """{cogs[0][0]} goes first: its __init__ binds the help command, as {COG_CLASS}\'s did."""\n'
            + adds)

    # __init__.py: the old header, every module in order, then the late binds.
    head = "".join(carry(p, f"{package}/__init__.py") for p in pieces if p.module == "__init__")
    load_lines = "".join(f'    "{_dotted(p)}",\n' for p in load)
    files[f"{package}/__init__.py"] = (
        f'"""The CricVerse bot, split out of the one-file bot.py by tools/split_bot.py.\n\n'
        f"Importing the package (or any module in it) runs the old header of bot.py,\n"
        f"loads every module in LOAD_ORDER, then calls each module's {BIND}().\n"
        f'"""\n' + head.lstrip("\n")
        + "\nimport importlib as _importlib\n\nLOAD_ORDER = (\n" + load_lines + ")\n\n"
        + "for _name in LOAD_ORDER:\n    _importlib.import_module(_name)\n"
        + "for _name in LOAD_ORDER:\n"
        + f"    _bind = getattr(_importlib.import_module(_name), \"{BIND}\", None)\n"
        + "    if _bind is not None:\n        _bind()\n")
    for path in load:
        folder = os.path.dirname(path)
        while folder and folder != package:
            files.setdefault(f"{folder}/__init__.py", "")
            folder = os.path.dirname(folder)

    # bot.py: entry point plus `bot.X` for every old top-level name.
    main_pieces = [p for p in pieces if p.module == "bot.py"]
    homes = defaultdict(list)
    for name, mod in definer.items():
        homes[_dotted(mod)].append(name)
    homes[package] = sorted(import_of)
    home_lines = ["_HOMES = {"]
    for mod in [package] + [_dotted(p) for p in load]:
        if homes.get(mod):
            home_lines.append(f'    "{mod}": (')
            names = sorted(homes[mod])
            for i in range(0, len(names), 6):
                home_lines.append("        " + " ".join(f'"{n}",' for n in names[i:i + 6]))
            home_lines.append("    ),")
    home_lines.append("}")
    # A __main__ block inside the old header (the sys.modules alias) runs before
    # the package loads; one after the code (bot.run) runs last.
    first_main = [p for p in main_pieces if all(q.module == "__init__" or q.kind == "main"
                                                for q in pieces if q.node.lineno < p.node.lineno)]
    last_main = [p for p in main_pieces if p not in first_main]
    entry_imports = import_block("bot.py")
    early_lines = [l for l in entry_imports.splitlines() if l.startswith(f"from {package}.")]
    plain_imports = "".join(l + "\n" for l in entry_imports.splitlines() if l not in early_lines)
    tail = "".join(lines[trailing[0] - 1:trailing[1]])
    for ln in range(trailing[0], trailing[1] + 1):
        emitted[ln] += 1
    files["bot.py"] = (
        f'"""Starts the bot: `python bot.py`. The code lives in the {package} package."""\n'
        + plain_imports
        + "".join(carry(p, "bot.py") for p in first_main)
        + f"\nimport {package}  # noqa: F401  (loads every module of the bot)\n"
        + "".join(l + "\n" for l in early_lines)
        + "\n# Every top-level name of the one-file bot.py and the module that now holds\n"
        + "# it, so `import bot; bot.X` keeps working for tests and tools.\n"
        + "\n".join(home_lines) + "\n"
        + "_NAMES = {name: module for module, names in _HOMES.items() for name in names}\n\n\n"
        + "def __getattr__(name):\n"
        + "    module = _NAMES.get(name)\n"
        + "    if module is None:\n"
        + "        raise AttributeError(f\"module {__name__!r} has no attribute {name!r}\")\n"
        + "    import importlib\n"
        + "    return getattr(importlib.import_module(module), name)\n"
        + "".join(carry(p, "bot.py") for p in last_main) + tail)

    # Every original line went out exactly once.
    bad = [(ln, emitted[ln]) for ln in range(1, nlines + 1) if emitted[ln] != 1]
    if bad:
        raise SplitError([f"internal: line {ln} emitted {n} times" for ln, n in bad[:20]])
    return files


# ---- merging edits made to an old one-file bot.py ----------------------------

class MergeConflict(SplitError):
    """Their edits and this branch's edits changed the same lines of the one-file bot.py.
    `text` is the merged bot.py with conflict markers."""

    def __init__(self, problems, text):
        super().__init__(problems)
        self.text = text


def merge_text(base, ours, theirs, labels=("ours", "base", "theirs")):
    """Three-way merge of three texts with `git merge-file`. Returns (text, conflicts)."""
    with tempfile.TemporaryDirectory(prefix="split_bot_merge_") as d:
        paths = []
        for name, text in (("ours", ours), ("base", base), ("theirs", theirs)):
            path = os.path.join(d, name)
            with open(path, "w", encoding="utf-8", newline="") as f:
                f.write(text)
            paths.append(path)
        cmd = ["git", "merge-file", "-p"]
        for label in labels:
            cmd += ["-L", label]
        out = subprocess.run(cmd + paths, capture_output=True, text=True, encoding="utf-8")
    if out.returncode < 0 or out.returncode > 127:
        raise RuntimeError(f"git merge-file failed: {out.stderr.strip()}")
    return out.stdout, out.returncode


def _note_key(note):
    """A note without its line numbers, which move when lines are added above."""
    return re.sub(r"\bline \d+\b", "line N", note)


def merge(base_source, ours_source, theirs_source, current, modules, cogs,
          package=PACKAGE, rewrites=DEFAULT_REWRITES, notes=None):
    """Carry edits made to an old one-file bot.py into the package as it is now.

    base_source    the one-file bot.py they started from
    theirs_source  their edited one-file bot.py
    ours_source    the one-file bot.py the package was generated from (SOURCE_COMMIT)
    current        {path: text} of the generated files on disk now, hand edits included

    Two three-way merges. First the one-file level: their edits (base to theirs) go
    onto ours, so lines this branch added that their file never had are kept. Then
    each generated file: the change from split(ours) to split(merged) goes onto the
    file on disk, so edits made by hand to the package since the split are kept.

    Returns (files, conflicts): the files that change, and the ones among them that
    hold conflict markers. Raises MergeConflict when the first merge conflicts and
    SplitError when the merged bot.py does not split.
    """
    notes = [] if notes is None else notes
    merged, n = merge_text(base_source, ours_source, theirs_source,
                           ("this branch", "their base", "their bot.py"))
    if n:
        raise MergeConflict([f"bot.py: {n} conflict(s) between their edits and this branch's edits"],
                            merged)
    was_notes, now_notes = [], []
    was = split(ours_source, modules, cogs, package=package, rewrites=rewrites, notes=was_notes)
    now = split(merged, modules, cogs, package=package, rewrites=rewrites, notes=now_notes)
    # Only what their edits brought is news; notes the package already had are not.
    seen = {_note_key(n) for n in was_notes}
    notes.extend(n for n in now_notes if _note_key(n) not in seen)
    files, conflicts = {}, []
    for path in sorted(set(was) | set(now)):
        old, new, disk = was.get(path), now.get(path), current.get(path)
        if old == new or disk == new:
            continue
        if new is None:
            notes.append(f"{path} is no longer generated; delete it if nothing imports it")
            continue
        if disk is None and old is not None:
            notes.append(f"{path} was deleted by hand but their edits change it; left deleted")
            continue
        if disk is None or disk == old:
            files[path] = new
            continue
        text, n = merge_text(old or "", disk, new, ("package now", "package as generated", "with their edits"))
        files[path] = text
        if n:
            conflicts.append(path)
    return files, conflicts


# ---- CLI ---------------------------------------------------------------------

def _read_bot(spec):
    """bot.py from a file path, or from a commit."""
    if os.path.isfile(spec):
        with open(spec, encoding="utf-8") as f:
            return f.read(), spec
    out = subprocess.run(["git", "show", f"{spec}:bot.py"], cwd=ROOT, capture_output=True, text=True)
    if out.returncode:
        sys.exit(out.stderr.strip())
    return out.stdout, f"{spec}:bot.py"


def _read_source(args):
    if args.source:
        return _read_bot(args.source)
    rev = args.from_commit or SOURCE_COMMIT
    if not rev:
        sys.exit("no source: pass --source PATH or --from-commit REV (SOURCE_COMMIT is not set)")
    return _read_bot(rev)


def _merge_main(args):
    if not args.base:
        sys.exit("--merge needs --base: the commit (or file) their bot.py started from")
    theirs, theirs_label = _read_bot(args.merge)
    base, base_label = _read_bot(args.base)
    ours, _ = _read_bot(SOURCE_COMMIT)
    current = {}
    for dirpath, _dirs, names in os.walk(os.path.join(ROOT, PACKAGE)):
        for n in names:
            if n.endswith(".py"):
                full = os.path.join(dirpath, n)
                with open(full, encoding="utf-8") as f:
                    current[os.path.relpath(full, ROOT).replace(os.sep, "/")] = f.read()
    with open(os.path.join(ROOT, "bot.py"), encoding="utf-8") as f:
        current["bot.py"] = f.read()
    notes = []
    try:
        files, conflicts = merge(base, ours, theirs, current, MODULES, COGS, notes=notes)
    except MergeConflict as e:
        out = os.path.join(ROOT, MERGED_NAME)
        with open(out, "w", encoding="utf-8") as f:
            f.write(e.text)
        for p in e.problems:
            print("  -", p)
        print(f"wrote {MERGED_NAME} with conflict markers (<<<<<<<). Resolve them, then run:\n"
              f"  python3 tools/split_bot.py --merge {MERGED_NAME} --base {SOURCE_COMMIT}")
        return 1
    except SplitError as e:
        print(f"merging {theirs_label} (from {base_label}) gave a bot.py that does not split:")
        for p in e.problems:
            print("  -", p)
        return 2
    for n in notes:
        print("note:", n)
    for path, text in sorted(files.items()):
        full = os.path.join(ROOT, path)
        os.makedirs(os.path.dirname(full) or ".", exist_ok=True)
        with open(full, "w", encoding="utf-8") as f:
            f.write(text)
        print("CONFLICT" if path in conflicts else "updated ", path)
    if conflicts:
        print(f"{len(conflicts)} file(s) have conflict markers (<<<<<<<): resolve them, "
              "then run python3 tools/run_tests.py")
        return 1
    print(f"merged {theirs_label} (from {base_label}) into {len(files)} file(s); "
          "now run python3 tools/run_tests.py")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--source")
    ap.add_argument("--from-commit")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--merge", metavar="THEIR_BOT_PY")
    ap.add_argument("--base", metavar="COMMIT_OR_FILE")
    args = ap.parse_args(argv)
    if args.merge:
        return _merge_main(args)
    source, label = _read_source(args)
    notes = []
    try:
        files = split(source, MODULES, COGS, notes=notes)
    except SplitError as e:
        print(f"split of {label} failed:")
        for p in e.problems:
            print("  -", p)
        return 2
    for n in notes:
        print("note:", n)
    stale = []
    pkg_dir = os.path.join(ROOT, PACKAGE)
    if os.path.isdir(pkg_dir):
        for dirpath, _dirs, names in os.walk(pkg_dir):
            for n in names:
                if n.endswith(".py"):
                    rel = os.path.relpath(os.path.join(dirpath, n), ROOT).replace(os.sep, "/")
                    if rel not in files:
                        stale.append(rel)
    if args.check:
        differ = []
        for path, text in sorted(files.items()):
            full = os.path.join(ROOT, path)
            if not os.path.exists(full) or open(full, encoding="utf-8").read() != text:
                differ.append(path)
        for path in differ:
            print("differs:", path)
        for path in stale:
            print("not generated:", path)
        if differ or stale:
            return 1
        print(f"{len(files)} files match the split of {label}")
        return 0
    for path, text in sorted(files.items()):
        full = os.path.join(ROOT, path)
        os.makedirs(os.path.dirname(full) or ".", exist_ok=True)
        with open(full, "w", encoding="utf-8") as f:
            f.write(text)
    for path in stale:
        print("warning: not generated by this split (delete it if it is left over):", path)
    print(f"wrote {len(files)} files from {label}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
