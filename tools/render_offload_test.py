"""Guard: Pillow renders never run on the event loop.

A render called straight from a coroutine freezes the whole bot for its length. Every
render must go through `await run_render(...)` (core/render_pool.py), which runs it
on the two-thread render pool. This test reads the source (it does not run the bot)
and fails on:

  - a renderer called directly in the body of an `async def`;
  - a renderer handed to asyncio.to_thread / run_in_executor (bypasses the cap);
  - a `run_render(...)` call that is not awaited (would hand a coroutine to discord.File);
  - a name in RENDERERS that no longer exists (renamed: update the list);
  - a blocking Mongo call from BLOCKING_DB made directly in a coroutine
    (those belong in asyncio.to_thread, so they never wait behind a render);
  - a module that uses asyncio or run_render without importing it.

A new render function belongs in RENDERERS. Calls inside a nested plain `def` or a
lambda are not flagged: those run wherever their caller runs them.

Run: python3 tools/render_offload_test.py            (the check)
     python3 tools/render_offload_test.py --report   (renders before an interaction's first response)
"""
import ast
import glob
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
os.chdir(ROOT)

SCAN_DIRS = ("cricverse", "league", "career", "core", "engine")

RENDERERS = (
    "generate_scorecard_from_data", "generate_t20wc_points_table", "generate_tbecs_super20_table",
    "generate_final_score_image", "render_career_card", "render_live_card",
    "generate_t20wc_knockouts_image", "compress_logo_bytes", "generate_tbecs_scorecard_from_data",
    "generate_ccodi_scorecard_from_data", "generate_tournament_score_image",
    "generate_theme_points_table", "generate_t20wc_super8_table", "generate_tbecs_group_table",
    "generate_tbecs_bracket", "_career_summary_image", "generate_test_summary_image",
    "render_wagon_wheel", "render_manhattan", "build_replay_gif", "build_drs_gif",
    "tbecs_fill_default_identity", "generate_ccodi_points_table", "generate_t20wc_match_banner",
    "_theme_logo_bytes", "generate_theme_fixtures_image",
)

# Blocking Mongo calls that coroutines must hand to asyncio.to_thread, spelled the way
# call sites write them. get_career is not here: it only reaches Mongo on a cache miss
# before the full career load, and it lives in owner code.
BLOCKING_DB = (
    "cstats.available_formats", "cstats.reset", "cstats.overview", "cstats.pitch_summary",
    "cstats.combo", "_conditions_embed", "CM.delete_career",
)

PASS = FAIL = 0


def ok(cond, label):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  ok   {label}")
    else:
        FAIL += 1
        print(f"  FAIL {label}")


def _ref(expr):
    """Name a callable expression the way a call site spells it: `f` or `mod.f` -> 'f'."""
    if isinstance(expr, ast.Name):
        return expr.id
    if isinstance(expr, ast.Attribute):
        return expr.attr
    return None


def _ref_choices(expr):
    """Every callable an expression may evaluate to: `a if c else b` -> both."""
    if isinstance(expr, ast.IfExp):
        return _ref_choices(expr.body) + _ref_choices(expr.orelse)
    r = _ref(expr)
    return [r] if r else []


class _Scan(ast.NodeVisitor):
    def __init__(self, path):
        self.path = path
        self.problems = []
        self.stack = []          # enclosing function nodes (def, async def, lambda)
        self.awaited = set()     # id() of calls that are the direct operand of await

    def _problem(self, node, name, reason):
        self.problems.append(f"{self.path}:{node.lineno} {name}: {reason}")

    def _in_async(self):
        return bool(self.stack) and isinstance(self.stack[-1], ast.AsyncFunctionDef)

    def _function(self, node):
        self.stack.append(node)
        self.generic_visit(node)
        self.stack.pop()

    visit_FunctionDef = visit_AsyncFunctionDef = visit_Lambda = _function

    def visit_Await(self, node):
        if isinstance(node.value, ast.Call):
            self.awaited.add(id(node.value))
        self.generic_visit(node)

    def visit_Call(self, node):
        name = _ref(node.func)
        if name in RENDERERS and self._in_async():
            self._problem(node, name, "renders on the event loop; use await run_render(...)")
        handed = None
        if name == "to_thread" and node.args:
            handed = node.args[0]
        elif name == "run_in_executor" and len(node.args) > 1:
            handed = node.args[1]
        for r in _ref_choices(handed) if handed is not None else ():
            if r in RENDERERS:
                self._problem(node, r, "use run_render so the render pool's cap applies")
        if self._in_async() and ast.unparse(node.func) in BLOCKING_DB:
            self._problem(node, ast.unparse(node.func),
                          "blocking Mongo call on the event loop; use asyncio.to_thread")
        if name == "run_render" and id(node) not in self.awaited:
            self._problem(node, "run_render", "run_render must be awaited")
        self.generic_visit(node)


def scan_source(text, path):
    """Problem lines ("path:line name: reason") for one module's source."""
    s = _Scan(path)
    s.visit(ast.parse(text, path))
    return s.problems


def unimported_helpers(text, path):
    """A module that calls asyncio.to_thread or run_render must import the name; a
    missing import would only fail as a NameError when that command runs."""
    tree = ast.parse(text, path)
    imported = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            imported |= {(a.asname or a.name).split(".")[0] for a in n.names}
        elif isinstance(n, ast.ImportFrom):
            imported |= {a.asname or a.name for a in n.names}
    used = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name) and n.id in ("asyncio", "run_render")}
    return [f"{path} {name}: used but never imported" for name in sorted(used - imported)]


def _files():
    return sorted(f for d in SCAN_DIRS for f in glob.glob(f"{d}/**/*.py", recursive=True))


def scan_tree():
    problems, defined = [], set()
    for f in _files():
        text = open(f, encoding="utf-8").read()
        problems += scan_source(text, f)
        defined |= {n.name for n in ast.walk(ast.parse(text, f))
                    if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
        problems += unimported_helpers(text, f)
    for name in RENDERERS:
        if name not in defined:
            problems.append(f"RENDERERS {name}: renderer renamed or removed; update RENDERERS")
    return problems


def report_undeferred():
    """Awaited renders in a coroutine taking `interaction`, with no defer()/response call
    on an earlier line of that function: these may now wait in the render queue before
    Discord's 3-second first-response window closes."""
    rows = []
    for f in _files():
        tree = ast.parse(open(f, encoding="utf-8").read(), f)
        for fn in ast.walk(tree):
            if not isinstance(fn, ast.AsyncFunctionDef):
                continue
            params = [a.arg for a in fn.args.args + fn.args.kwonlyargs]
            if "interaction" not in params:
                continue
            responded = [c.lineno for c in ast.walk(fn) if isinstance(c, ast.Call) and (
                _ref(c.func) == "defer"
                or (isinstance(c.func, ast.Attribute) and _ref(c.func.value) == "response"))]
            for c in ast.walk(fn):
                if isinstance(c, ast.Call) and _ref(c.func) == "run_render":
                    if not any(line < c.lineno for line in responded):
                        what = ast.unparse(c.args[0]) if c.args else "?"
                        rows.append(f"{f}:{c.lineno} {fn.name}: {what}")
    return rows


SELF_CHECKS = (
    ("direct call in a coroutine is flagged",
     "async def f(m):\n    x = generate_final_score_image(m)\n", 1),
    ("attribute call in a coroutine is flagged",
     "async def f(s):\n    return BC.render_live_card(s)\n", 1),
    ("call inside a nested plain def is not flagged",
     "async def f(m):\n    def g():\n        return generate_final_score_image(m)\n    return g\n", 0),
    ("call in a plain def is not flagged",
     "def f(m):\n    return generate_final_score_image(m)\n", 0),
    ("awaited run_render passes",
     "async def f(m):\n    x = await run_render(generate_final_score_image, m)\n", 0),
    ("run_render inside discord.File args passes when awaited",
     "async def f(m):\n    return discord.File(await run_render(render_career_card, m), 'c.png')\n", 0),
    ("bare run_render is flagged",
     "async def f(m):\n    x = run_render(generate_final_score_image, m)\n", 1),
    ("asyncio.to_thread with a renderer is flagged",
     "async def f(s):\n    return await asyncio.to_thread(BC.render_live_card, s)\n", 1),
    ("run_in_executor with a renderer is flagged",
     "async def f(s):\n    return await loop.run_in_executor(None, render_wagon_wheel, s)\n", 1),
    ("to_thread with a conditional renderer is flagged",
     "async def f(m, c):\n    return await asyncio.to_thread(render_career_card if c else make_text, m)\n", 1),
    ("blocking Mongo call in a coroutine is flagged",
     "async def f():\n    ok = cstats.reset()\n", 1),
    ("blocking Mongo call through to_thread passes",
     "async def f():\n    ok = await asyncio.to_thread(cstats.reset)\n", 0),
    ("blocking Mongo call in a nested plain def is not flagged",
     "async def f(p):\n    def g():\n        return _conditions_embed(p, None, 't20')\n    return g\n", 0),
    ("to_thread with other work passes",
     "async def f():\n    return await asyncio.to_thread(save_data_to_bin)\n", 0),
)


def main():
    if "--report" in sys.argv:
        rows = report_undeferred()
        print("\n".join(rows) or "no renders before an interaction's first response")
        print(f"\n{len(rows)} site(s)")
        return
    for label, src, want in SELF_CHECKS:
        got = scan_source(src, "<sample>")
        ok(len(got) == want, f"{label} ({len(got)} problem(s))")
    ok(len(unimported_helpers("async def f(m):\n    return await run_render(g, m)\n", "<sample>")) == 1,
       "run_render without its import is flagged")
    ok(not unimported_helpers("from core.render_pool import run_render\nimport asyncio\n"
                              "async def f(m):\n    await asyncio.to_thread(h)\n    return await run_render(g, m)\n",
                              "<sample>"), "imported run_render and asyncio pass")
    problems = scan_tree()
    for p in problems:
        print(f"       {p}")
    ok(not problems, f"no renders or blocking Mongo calls on the event loop in {', '.join(SCAN_DIRS)} ({len(problems)} problem(s))")
    if FAIL:
        print(f"\n{FAIL} CHECK(S) FAILED, {PASS} passed")
        sys.exit(1)
    print(f"\nALL {PASS} CHECKS PASSED")


if __name__ == "__main__":
    main()
