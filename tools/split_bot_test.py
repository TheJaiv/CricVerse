"""Tests for tools/split_bot.py on small fake bot.py files.

Each test splits a made-up source into a package with its own name, writes it
to a temp folder and imports it, so tests never touch the real bot.

Run: python3 tools/split_bot_test.py
"""
import asyncio
import importlib
import importlib.util
import itertools
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import traceback

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import split_bot as S  # noqa: E402

_ids = itertools.count(1)
_roots = []

BASE = """\
import os
import json
from collections import OrderedDict, deque

ALPHA = 1


def use_later():
    return DELTA * 10


def alpha_plus():
    return ALPHA + 1


def where():
    return os.sep


# Charlie starts the second module.
CHARLIE = ALPHA + 2


def use_earlier():
    return alpha_plus() + CHARLIE


QUEUE = deque()
DELTA = 4
"""
BASE_MODS = [("m1.py", "ALPHA"), ("m2.py", "CHARLIE")]

COG_SRC = '''\
import discord
from discord.ext import commands

FIRST = 1


def helper_value():
    return 41


SECOND = 2


class PrefixCog(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.marker = "init"

    @commands.Cog.listener()
    async def on_command_error(self, ctx, error):
        pass

    def _h(self):
        return helper_value() + 1

    @commands.command(name="alpha", aliases=["al"])
    async def alpha_cmd(self, ctx):
        """Alpha help."""
        return self._h()

    @commands.group(name="grp", invoke_without_command=True)
    async def grp(self, ctx):
        return "group"

    @grp.command(name="sub")
    async def grp_sub(self, ctx):
        return self._h() + 1
'''
COG_MODS = [("m1.py", "FIRST"), ("m2.py", "SECOND")]
COG_TABLE = [("AlphaCog", "alpha.py", ["alpha_cmd"]), ("GroupCog", "group.py", ["grp"])]


def run_split(src, mods, cogs=(), rewrites=()):
    pkg = f"splitpkg{next(_ids)}"
    modules = [(f"{pkg}/{p}", anchor, f"{p} of the test") for p, anchor in mods]
    cog_rows = [(c, f"{pkg}/cogs/{p}", f"{c} of the test", names) for c, p, names in cogs]
    notes = []
    files = S.split(textwrap.dedent(src), modules, cog_rows, package=pkg,
                    rewrites=rewrites, notes=notes)
    return pkg, files, notes


def write(files):
    root = tempfile.mkdtemp(prefix="split_bot_test_")
    _roots.append(root)
    for path, text in files.items():
        full = os.path.join(root, path)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w", encoding="utf-8") as f:
            f.write(text)
    return root


def load(src, mods, cogs=(), rewrites=()):
    pkg, files, notes = run_split(src, mods, cogs, rewrites)
    root = write(files)
    sys.path.insert(0, root)
    importlib.import_module(pkg)
    return pkg, files, notes, root


def mod(name):
    return importlib.import_module(name)


def load_entry(root, pkg):
    spec = importlib.util.spec_from_file_location(f"{pkg}_entry", os.path.join(root, "bot.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def expect_error(src, mods, needle, cogs=(), rewrites=()):
    try:
        run_split(src, mods, cogs, rewrites)
    except S.SplitError as e:
        text = "\n".join(e.problems)
        assert needle in text, f"error does not mention {needle!r}:\n{text}"
        return text
    raise AssertionError(f"split did not fail (expected an error about {needle!r})")


def cog_bot(pkg):
    import discord
    from discord.ext import commands
    bot = commands.Bot(command_prefix="!", intents=discord.Intents.none(), help_command=None)
    asyncio.run(mod(f"{pkg}.cogs.registry").add_prefix_cogs(bot))
    return bot


# ---- tests -----------------------------------------------------------------

def test_statements_follow_anchors():
    pkg, files, _ = run_split(BASE, BASE_MODS)
    m1, m2 = files[f"{pkg}/m1.py"], files[f"{pkg}/m2.py"]
    for name in ("ALPHA = 1", "def use_later", "def alpha_plus", "def where"):
        assert name in m1 and name not in m2, name
    for name in ("CHARLIE = ", "def use_earlier", "QUEUE = ", "DELTA = 4"):
        assert name in m2 and name not in m1, name


def test_comments_travel_with_statement():
    pkg, files, _ = run_split(BASE, BASE_MODS)
    m2 = files[f"{pkg}/m2.py"]
    assert "# Charlie starts the second module.\nCHARLIE = ALPHA + 2" in m2
    assert "Charlie starts" not in files[f"{pkg}/m1.py"]


def test_earlier_name_gets_top_import():
    pkg, files, _, _ = load(BASE, BASE_MODS)
    m2 = files[f"{pkg}/m2.py"]
    assert f"from {pkg}.m1 import ALPHA, alpha_plus\n" in m2, m2
    assert m2.index(f"from {pkg}.m1 import") < m2.index("CHARLIE = ")
    assert mod(f"{pkg}.m2").CHARLIE == 3
    assert mod(f"{pkg}.m2").use_earlier() == 5


def test_later_name_bound_after_load():
    pkg, files, _, _ = load(BASE, BASE_MODS)
    m1 = files[f"{pkg}/m1.py"]
    assert f"def {S.BIND}():" in m1
    assert f"    from {pkg}.m2 import DELTA" in m1
    assert "DELTA" not in m1.split(f"def {S.BIND}")[0].split("def use_later")[0]
    assert mod(f"{pkg}.m1").use_later() == 40
    assert S.BIND not in files[f"{pkg}/m2.py"]


def test_import_any_module_first():
    pkg, files, _ = run_split(BASE, BASE_MODS)
    root = write(files)
    code = (f"import {pkg}.m2 as b\nimport {pkg}.m1 as a\n"
            "print(a.use_later(), b.use_earlier(), b.ALPHA is a.ALPHA)")
    out = subprocess.run([sys.executable, "-c", code], cwd=root, capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    assert out.stdout.split() == ["40", "5", "True"], out.stdout


def test_local_shadow_gets_no_import():
    src = BASE.replace("def use_later():\n    return DELTA * 10",
                       "def use_later():\n    DELTA = 2\n    return DELTA * 10")
    pkg, files, _, _ = load(src, BASE_MODS)
    assert S.BIND not in files[f"{pkg}/m1.py"]
    assert mod(f"{pkg}.m1").use_later() == 20


def test_import_time_forward_use_is_an_error():
    src = BASE.replace("ALPHA = 1\n", "ALPHA = 1\nEARLY = DELTA\n")
    text = expect_error(src, BASE_MODS, "'DELTA'")
    assert "while the module loads" in text
    deco = BASE.replace("def alpha_plus():", "@decorate_later\ndef alpha_plus():") + \
        "\n\ndef decorate_later(f):\n    return f\n"
    expect_error(deco, BASE_MODS, "'decorate_later'")


def test_only_used_original_imports_copied():
    pkg, files, _ = run_split(BASE, BASE_MODS)
    m1, m2 = files[f"{pkg}/m1.py"], files[f"{pkg}/m2.py"]
    assert "import os\n" in m1 and "import os\n" not in m2
    assert "from collections import deque\n" in m2
    assert "OrderedDict" not in m1 + m2 and "json" not in m1 + m2
    init = files[f"{pkg}/__init__.py"]
    assert "import json\n" in init and "from collections import OrderedDict, deque\n" in init


def test_try_block_names_defined():
    src = BASE.replace("ALPHA = 1\n", textwrap.dedent("""\
        ALPHA = 1

        try:
            import no_such_module_xyz as LOADER
            LOADER_OK = True
        except ImportError as _load_err:
            LOADER = None
            LOADER_OK = False
            LOAD_ERR = str(_load_err)
        """)) + "\n\ndef loader_state():\n    return LOADER, LOADER_OK, LOAD_ERR[:2]\n"
    pkg, files, notes, _ = load(src, BASE_MODS)
    assert f"from {pkg}.m1 import ALPHA, LOADER, LOADER_OK, LOAD_ERR, alpha_plus\n" in files[f"{pkg}/m2.py"]
    assert mod(f"{pkg}.m2").loader_state() == (None, False, "No")
    assert not notes, notes


def test_duplicate_empty_dict_dropped():
    src = BASE.replace("ALPHA = 1\n", "ALPHA = 1\nREG = {}\n").replace(
        "QUEUE = deque()\n", "# second copy of the registry\nREG = {}\n\n\ndef reg():\n    return REG\n\n\nQUEUE = deque()\n")
    pkg, files, notes, _ = load(src, BASE_MODS)
    m2 = files[f"{pkg}/m2.py"]
    assert "REG = {}" not in m2 and "# second copy of the registry" in m2
    assert any("dropped line" in n and "REG" in n for n in notes), notes
    assert mod(f"{pkg}.m2").reg() is mod(f"{pkg}.m1").REG


def test_same_module_rebinding_kept():
    src = BASE.replace("ALPHA = 1\n", "ALPHA = 1\nFLAG = True\nFLAG = False\n")
    pkg, files, notes, _ = load(src, BASE_MODS)
    m1 = files[f"{pkg}/m1.py"]
    assert "FLAG = True\nFLAG = False\n" in m1
    assert mod(f"{pkg}.m1").FLAG is False and not notes


def test_other_duplicate_is_an_error():
    src = BASE + "\n\ndef alpha_plus():\n    return 0\n"
    expect_error(src, BASE_MODS, "'alpha_plus' is bound in")
    src = BASE.replace("ALPHA = 1\n", "ALPHA = 1\nTABLE = {}\n") + "\nTABLE = {1: 2}\n"
    expect_error(src, BASE_MODS, "'TABLE' is bound in")
    src = BASE + "\nos = None\n"
    expect_error(src, BASE_MODS, "'os' is bound by an import")


def test_new_symbol_follows_anchor():
    src = BASE.replace("def use_earlier():", "def brand_new():\n    return CHARLIE\n\n\ndef use_earlier():")
    pkg, files, _, _ = load(src, BASE_MODS)
    assert "def brand_new" in files[f"{pkg}/m2.py"]
    assert mod(f"{pkg}.m2").brand_new() == 3


def test_cogs_split_by_table():
    pkg, files, _, _ = load(COG_SRC, COG_MODS, COG_TABLE)
    bot = cog_bot(pkg)
    assert set(bot.cogs) == {"AlphaCog", "GroupCog"}, set(bot.cogs)
    alpha, sub = bot.get_command("alpha"), bot.get_command("grp sub")
    assert type(alpha.cog).__name__ == "AlphaCog" and alpha.aliases == ["al"] and alpha.help == "Alpha help."
    assert type(sub.cog).__name__ == "GroupCog" and type(bot.get_command("grp").cog).__name__ == "GroupCog"
    assert bot.cogs["AlphaCog"].marker == "init", "first cog keeps the original __init__"
    assert bot.cogs["GroupCog"].bot is bot
    assert asyncio.run(alpha.callback(alpha.cog, None)) == 42
    assert asyncio.run(sub.callback(sub.cog, None)) == 43
    reg = files[f"{pkg}/cogs/registry.py"]
    assert reg.index("AlphaCog(bot)") < reg.index("GroupCog(bot)")


def test_helpers_go_to_base():
    pkg, files, _ = run_split(COG_SRC, COG_MODS, COG_TABLE)
    base = files[f"{pkg}/cogs/base.py"]
    assert "class PrefixCogBase(commands.Cog):" in base and "def _h(self)" in base
    assert f"from {pkg}.m1 import helper_value" in base
    for path in ("alpha.py", "group.py"):
        text = files[f"{pkg}/cogs/{path}"]
        assert "def _h(self)" not in text and f"from {pkg}.cogs.base import PrefixCogBase" in text
    assert "@commands.command" not in base and "@commands.group" not in base


def test_listener_not_in_base():
    pkg, files, _, _ = load(COG_SRC, COG_MODS, COG_TABLE)
    assert "on_command_error" not in files[f"{pkg}/cogs/base.py"]
    assert "on_command_error" in files[f"{pkg}/cogs/alpha.py"]
    bot = cog_bot(pkg)
    assert len(bot.extra_events.get("on_command_error", [])) == 1


def test_unassigned_method_is_an_error():
    table = [("AlphaCog", "alpha.py", ["alpha_cmd"]), ("GroupCog", "group.py", [])]
    expect_error(COG_SRC, COG_MODS, "'grp'", table)
    table = [("AlphaCog", "alpha.py", ["alpha_cmd", "grp"]), ("GroupCog", "group.py", ["grp"])]
    expect_error(COG_SRC, COG_MODS, "two cog rows", table)
    table = COG_TABLE + [("ExtraCog", "extra.py", ["missing_cmd"])]
    expect_error(COG_SRC, COG_MODS, "'missing_cmd'", table)


def test_cross_cog_command_call_is_an_error():
    src = COG_SRC.replace('return "group"', "return await self.alpha_cmd.callback(self, ctx)")
    expect_error(src, COG_MODS, "self.alpha_cmd", COG_TABLE)
    same = COG_SRC.replace("return self._h() + 1", "return await self.grp.callback(self, ctx)")
    run_split(same, COG_MODS, COG_TABLE)   # a call inside one cog is fine


def test_line_rewrite_missing_is_an_error():
    expect_error(BASE, BASE_MODS, "exactly once", rewrites=(("not in the source", "x"),))
    src = BASE.replace("return ALPHA + 1", "return ALPHA + 1  # old line")
    pkg, files, _ = run_split(src, BASE_MODS, rewrites=(("return ALPHA + 1  # old line", "return ALPHA + 100"),))
    assert "return ALPHA + 100\n" in files[f"{pkg}/m1.py"] and "old line" not in files[f"{pkg}/m1.py"]


def test_file_path_points_at_repo_root():
    src = BASE.replace("ALPHA = 1\n", "ALPHA = 1\n").replace(
        "QUEUE = deque()\n",
        "QUEUE = deque()\n\n\ndef repo_root():\n    return os.path.dirname(os.path.abspath(__file__))\n")
    mods = [("m1.py", "ALPHA"), ("deep/inner.py", "CHARLIE")]
    pkg, files, _, root = load(src, mods)
    assert os.path.realpath(mod(f"{pkg}.deep.inner").repo_root()) == os.path.realpath(root)
    other = src.replace("os.path.dirname(os.path.abspath(__file__))", "os.path.abspath(__file__)")
    expect_error(other, mods, "__file__")


def test_every_line_kept_once():
    src = BASE + "\nPREFIX_ONLY = 'x'\n" + COG_SRC.split("SECOND = 2\n", 1)[1]
    src = "from discord.ext import commands\n" + src.replace("import os\n", "import os\n", 1)
    src = src.replace("FIRST", "ALPHA").replace("helper_value()", "alpha_plus()")
    pkg, files, _ = run_split(src, BASE_MODS, COG_TABLE)
    joined = "".join(text for path, text in files.items())
    for line in textwrap.dedent(src).splitlines():
        if not line.strip() or line.startswith(("import ", "from ")) or line.startswith("class PrefixCog("):
            continue
        n = joined.count(line + "\n")
        assert n >= 1, f"line lost: {line!r}"
    for marker in ("PREFIX_ONLY = 'x'", "DELTA = 4", "async def grp_sub", '"""Alpha help."""'):
        assert joined.count(marker) == 1, marker


def test_old_names_resolve_through_bot():
    src = BASE + '\n\nif __name__ == "__main__":\n    print(use_earlier())\n'
    pkg, files, _, root = load(src, BASE_MODS)
    entry = load_entry(root, pkg)
    assert entry.DELTA == 4 and entry.use_earlier() == 5
    assert entry.alpha_plus is mod(f"{pkg}.m1").alpha_plus
    assert entry.deque is mod(f"{pkg}.m2").deque
    assert entry.QUEUE is mod(f"{pkg}.m2").QUEUE
    try:
        entry.NOT_A_NAME
    except AttributeError:
        pass
    else:
        raise AssertionError("unknown name did not raise AttributeError")
    out = subprocess.run([sys.executable, "bot.py"], cwd=root, capture_output=True, text=True)
    assert out.returncode == 0 and out.stdout.strip() == "5", (out.stdout, out.stderr)


def test_statement_after_cog_class_is_an_error():
    expect_error(COG_SRC + "\nLATE = 1\n", COG_MODS, "after class PrefixCog", COG_TABLE)


def test_missing_anchor_is_an_error():
    expect_error(BASE, BASE_MODS + [("m3.py", "NOPE")], "'NOPE'")
    expect_error(BASE, [("m1.py", "CHARLIE"), ("m2.py", "ALPHA")], "out of table order")


def test_missing_anchor_reported_once():
    text = expect_error(BASE, [("m1.py", "ALPHA"), ("m3.py", "NOPE"), ("m2.py", "CHARLIE")], "'NOPE'")
    assert len(text.splitlines()) == 1 and "out of table order" not in text, text


# ---- merge: edits made to an old one-file bot.py, carried into the package ----

THEIR_EDIT = BASE.replace("return os.sep", "return os.sep * 2")


def merge_case(base, ours, theirs, hand=(), mods=BASE_MODS):
    """Split `ours` (the package's source), apply hand edits to the generated files,
    then merge their edits (base -> theirs) into it."""
    pkg = f"splitpkg{next(_ids)}"
    modules = [(f"{pkg}/{p}", anchor, f"{p} of the test") for p, anchor in mods]
    current = S.split(ours, modules, [], package=pkg, rewrites=())
    for rel, old, new in hand:
        path = f"{pkg}/{rel}"
        assert current[path].count(old) == 1, (path, old)
        current[path] = current[path].replace(old, new)
    files, conflicts = S.merge(base, ours, theirs, current, modules, [], package=pkg, rewrites=())
    return pkg, files, conflicts


def test_merge_carries_their_edit_and_keeps_hand_edits():
    pkg, files, conflicts = merge_case(
        BASE, BASE, THEIR_EDIT, hand=[("m1.py", "return ALPHA + 1", "return ALPHA + 1  # hand")])
    m1 = files[f"{pkg}/m1.py"]
    assert "return os.sep * 2" in m1 and "return ALPHA + 1  # hand" in m1, m1
    assert conflicts == [] and f"{pkg}/m2.py" not in files, (conflicts, sorted(files))


def test_merge_keeps_branch_only_edits():
    ours = BASE.replace("ALPHA = 1\n", "ALPHA = 1\nBRANCH = 7\n")
    pkg, files, conflicts = merge_case(BASE, ours, THEIR_EDIT)
    m1 = files[f"{pkg}/m1.py"]
    assert "BRANCH = 7" in m1 and "return os.sep * 2" in m1 and not conflicts, m1


def test_merge_needs_no_new_anchor_in_their_base():
    ours = BASE + "\nECHO = 5\n"
    pkg, files, conflicts = merge_case(BASE, ours, THEIR_EDIT, mods=BASE_MODS + [("m3.py", "ECHO")])
    assert "return os.sep * 2" in files[f"{pkg}/m1.py"] and f"{pkg}/m3.py" not in files and not conflicts


def test_merge_their_new_function_lands_in_its_module():
    theirs = BASE.replace("QUEUE = deque()\n", "QUEUE = deque()\n\n\ndef their_new():\n    return QUEUE\n")
    pkg, files, conflicts = merge_case(BASE, BASE, theirs)
    assert "def their_new():" in files[f"{pkg}/m2.py"] and f"{pkg}/m1.py" not in files and not conflicts


def test_merge_conflicting_hand_edit_marks_the_file():
    pkg, files, conflicts = merge_case(
        BASE, BASE, THEIR_EDIT, hand=[("m1.py", "return os.sep", "return os.sep * 3")])
    assert conflicts == [f"{pkg}/m1.py"], conflicts
    m1 = files[f"{pkg}/m1.py"]
    assert "<<<<<<<" in m1 and "os.sep * 2" in m1 and "os.sep * 3" in m1, m1


def test_merge_one_file_conflict_is_an_error():
    try:
        merge_case(BASE, BASE.replace("DELTA = 4", "DELTA = 5"), BASE.replace("DELTA = 4", "DELTA = 6"))
    except S.MergeConflict as e:
        assert "conflict" in "\n".join(e.problems)
        assert "<<<<<<<" in e.text and "DELTA = 5" in e.text and "DELTA = 6" in e.text, e.text
        return
    raise AssertionError("merge did not stop on a conflict in bot.py")


def test_merge_reports_only_new_notes():
    dup = BASE.replace("ALPHA = 1\n", "ALPHA = 1\nSEEN = {}\n").replace("DELTA = 4\n", "DELTA = 4\nSEEN = {}\n")
    pkg = f"splitpkg{next(_ids)}"
    modules = [(f"{pkg}/{p}", anchor, f"{p} of the test") for p, anchor in BASE_MODS]
    current = S.split(dup, modules, [], package=pkg, rewrites=())
    theirs = dup.replace("return os.sep", "return os.sep * 2").replace("ALPHA = 1\n", "ALPHA = 1\nNEW1 = 1\n")
    notes = []
    files, _ = S.merge(dup, dup, theirs, current, modules, [], package=pkg, rewrites=(), notes=notes)
    assert files and notes == [], notes


def test_merge_without_their_edits_changes_nothing():
    _pkg, files, conflicts = merge_case(
        BASE, BASE, BASE, hand=[("m1.py", "return ALPHA + 1", "return ALPHA + 1  # hand")])
    assert files == {} and conflicts == [], (files, conflicts)


def main():
    tests = [(n, f) for n, f in globals().items() if n.startswith("test_") and callable(f)]
    failed = 0
    try:
        for name, fn in tests:
            try:
                fn()
                print(f"PASS  {name}")
            except Exception:
                failed += 1
                print(f"FAIL  {name}")
                traceback.print_exc()
    finally:
        for root in _roots:
            shutil.rmtree(root, ignore_errors=True)
    if failed:
        print(f"{failed} of {len(tests)} TESTS FAILED")
        return 1
    print(f"ALL {len(tests)} TESTS PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
