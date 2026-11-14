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
  - a module that uses asyncio or run_render without importing it;
  - a renderer used as a value (passed along to be called later), which hides
    the eventual call from this check;
  - in a coroutine taking `interaction`, an awaited render before the interaction is
    answered: the render may wait behind others past Discord's 3-second limit, so
    defer() first (an early error reply in an `if` that returns does not count).

A new render function belongs in RENDERERS. Calls inside a nested plain `def` or a
lambda are not flagged: those run wherever their caller runs them.

Run: python3 tools/render_offload_test.py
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
    "generate_test_scorecard_image", "generate_ccodi_points_table", "generate_t20wc_match_banner",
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


def _choice_nodes(expr):
    """The expression nodes `_ref_choices` names."""
    if isinstance(expr, ast.IfExp):
        return _choice_nodes(expr.body) + _choice_nodes(expr.orelse)
    return [expr]


class _Scan(ast.NodeVisitor):
    def __init__(self, path):
        self.path = path
        self.problems = []
        self.stack = []          # enclosing function nodes (def, async def, lambda)
        self.awaited = set()     # id() of calls that are the direct operand of await
        self.accounted = set()   # id() of renderer references already judged by visit_Call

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

    def _value(self, node):
        """A renderer named anywhere but as a callee or run_render's first argument is
        handed to code that may call it on the event loop (a button passing it to a
        helper, a dict of renderers): call it through run_render where it is named."""
        if (isinstance(node.ctx, ast.Load) and _ref(node) in RENDERERS
                and id(node) not in self.accounted):
            self._problem(node, _ref(node), "renderer passed as a value; call it with await run_render(...) here")
        self.generic_visit(node)

    visit_Name = visit_Attribute = _value

    def visit_Call(self, node):
        name = _ref(node.func)
        self.accounted.add(id(node.func))
        if name == "run_render" and node.args:
            self.accounted.add(id(node.args[0]))
        if name in RENDERERS and self._in_async():
            self._problem(node, name, "renders on the event loop; use await run_render(...)")
        handed = None
        if name == "to_thread" and node.args:
            handed = node.args[0]
        elif name == "run_in_executor" and len(node.args) > 1:
            handed = node.args[1]
        if handed is not None:
            self.accounted |= {id(n) for n in _choice_nodes(handed)}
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
    return ["bot.py"] + sorted(f for d in SCAN_DIRS for f in glob.glob(f"{d}/**/*.py", recursive=True))


def scan_tree():
    problems, defined = [], set()
    for f in _files():
        text = open(f, encoding="utf-8").read()
        problems += scan_source(text, f)
        defined |= {n.name for n in ast.walk(ast.parse(text, f))
                    if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
        problems += unimported_helpers(text, f)
        problems += undeferred_renders(ast.parse(text, f), f)
    for name in RENDERERS:
        if name not in defined:
            problems.append(f"RENDERERS {name}: renderer renamed or removed; update RENDERERS")
    return problems


# Coroutines that take `interaction` but answer through channel.send, so no 3-second
# first-response window applies to their renders.
NO_WINDOW = {"prompt_over_pacing_hub"}


def _is_response_call(c):
    return isinstance(c, ast.Call) and (
        _ref(c.func) == "defer"
        or (isinstance(c.func, ast.Attribute) and _ref(c.func.value) == "response"))


def _exits(block):
    return bool(block) and isinstance(block[-1], (ast.Return, ast.Raise))


def undeferred_renders(tree, path):
    """Awaited renders in a coroutine taking `interaction` that can run before its first
    response. Rendering there means waiting in the render queue inside Discord's
    3-second window. A response only counts when it comes before the render on the
    way through: one inside an `if` branch that returns (an early error reply) does
    not, and neither does a response call the render sits inside the arguments of."""
    rows = []
    for fn in ast.walk(tree):
        if not isinstance(fn, ast.AsyncFunctionDef) or fn.name in NO_WINDOW:
            continue
        if "interaction" not in [a.arg for a in fn.args.args + fn.args.kwonlyargs]:
            continue
        # (first line, last line, response call ids) of each `if` branch that returns
        exiting = []
        for n in ast.walk(fn):
            if isinstance(n, ast.If):
                for block in (n.body, n.orelse):
                    if _exits(block):
                        ids = {id(c) for st in block for c in ast.walk(st) if _is_response_call(c)}
                        exiting.append((block[0].lineno, block[-1].end_lineno, ids))
        responses = [c for c in ast.walk(fn) if _is_response_call(c)]
        for c in ast.walk(fn):
            if not (isinstance(c, ast.Call) and _ref(c.func) == "run_render"):
                continue
            # A response in a returning branch is an early exit, unless the render is
            # in that same branch (then the response is on its way to the render).
            early = set()
            for first, last, ids in exiting:
                if not first <= c.lineno <= last:
                    early |= ids
            before = [r for r in responses if id(r) not in early
                      and (r.end_lineno, r.end_col_offset) <= (c.lineno, c.col_offset)]
            if not before:
                what = ast.unparse(c.args[0]) if c.args else "?"
                rows.append(f"{path}:{c.lineno} {fn.name}: renders {what} before the interaction "
                            "is answered; defer() first")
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
    ("renderer passed to a helper is flagged",
     "async def f(self, i):\n    await self._swap(i, generate_test_summary_image, 'a.png')\n", 1),
    ("renderer stored in a table is flagged",
     "GENS = {'card': render_career_card}\n", 1),
    ("attribute renderer passed as a value is flagged",
     "def f(cb):\n    cb(BC.render_live_card)\n", 1),
)

# (label, source, problems) for the interaction-window rule.
WINDOW_CHECKS = (
    ("render after defer passes",
     "async def f(interaction):\n    await interaction.response.defer()\n"
     "    b = await run_render(render_career_card, 1)\n", 0),
    ("render before any response is flagged",
     "async def f(interaction):\n    b = await run_render(render_career_card, 1)\n"
     "    await interaction.response.send_message(file=b)\n", 1),
    ("early error reply does not count as answering",
     "async def f(interaction, x):\n    if not x:\n"
     "        return await interaction.response.send_message('no')\n"
     "    b = await run_render(render_career_card, 1)\n", 1),
    ("defer inside the same returning branch counts",
     "async def f(interaction, img):\n    if img:\n"
     "        await interaction.response.defer()\n"
     "        b = await run_render(compress_logo_bytes, img)\n"
     "        return await interaction.followup.send('ok')\n", 0),
    ("render inside the response call's own arguments is flagged",
     "async def f(interaction):\n    await interaction.response.send_message(\n"
     "        file=discord.File(await run_render(render_career_card, 1)))\n", 1),
    ("coroutine without an interaction is not checked",
     "async def f(channel):\n    b = await run_render(render_career_card, 1)\n", 0),
    ("listed channel.send coroutine is not checked",
     "async def prompt_over_pacing_hub(interaction):\n    b = await run_render(render_career_card, 1)\n", 0),
)


def main():
    for label, src, want in SELF_CHECKS:
        got = scan_source(src, "<sample>")
        ok(len(got) == want, f"{label} ({len(got)} problem(s))")
    for label, src, want in WINDOW_CHECKS:
        got = undeferred_renders(ast.parse(src), "<sample>")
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
