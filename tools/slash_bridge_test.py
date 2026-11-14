"""Slash mirrors of the `cv` commands (cricverse/slash_bridge.py).

Part 1 builds the real command map on the real bot and checks it against Discord's
rules: every mapped prefix command exists, names and descriptions are valid, no group
has more than 25 entries, the global top level stays well under 100, and no mapped
command reads the invoking message (a slash command has none).

Part 2 runs a toy cog through the same bridge with a fake interaction and checks how a
slash invocation is answered: the first `ctx.send` answers the interaction, later
sends go to the channel, a slow command is deferred in time, and a command that only
posts in the channel (or posts nothing) does not leave Discord's "thinking..." behind.

Run: python3 tools/slash_bridge_test.py
"""
import ast
import asyncio
import importlib
import inspect
import os
import re
import sys
import textwrap
from types import SimpleNamespace

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.chdir(ROOT)
os.environ.setdefault("CRICVERSE_STATS_LOCAL_ONLY", "1")
os.environ["MONGO_URI"] = ""

import discord  # noqa: E402
from discord import app_commands  # noqa: E402
from discord.ext import commands  # noqa: E402

PASS = FAIL = 0


def ok(cond, label):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  ok   {label}")
    else:
        FAIL += 1
        print(f"  FAIL {label}")


NAME_RE = re.compile(r"^[-_a-z0-9]{1,32}$")


def walk(group, depth=1):
    """(app command, depth, parent group) for every command under a group."""
    for c in group.commands:
        if isinstance(c, app_commands.Group):
            yield c, depth + 1, group
            yield from walk(c, depth + 1)
        else:
            yield c, depth + 1, group


def reads_message(callback):
    """Places where the command body, or a helper it hands ctx to, reads ctx.message."""
    hits = []
    src = textwrap.dedent(inspect.getsource(callback))
    if "ctx.message" in src:
        hits.append(callback.__qualname__)
    tree = ast.parse(src)
    cls = None
    owner = callback.__qualname__.rpartition(".")[0]
    mod = sys.modules.get(callback.__module__)
    if mod is not None and owner:
        cls = getattr(mod, owner, None)
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        if not any(isinstance(a, ast.Name) and a.id == "ctx" for a in node.args):
            continue
        fn = None
        if isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name) \
                and node.func.value.id == "self" and cls is not None:
            fn = getattr(cls, node.func.attr, None)
        elif isinstance(node.func, ast.Name):
            fn = callback.__globals__.get(node.func.id)
        if inspect.isfunction(fn):
            try:
                helper = inspect.getsource(fn)
            except (OSError, TypeError):
                continue
            first = list(inspect.signature(fn).parameters)
            pname = next((p for p in first if p not in ("self", "cls")), "ctx")
            if f"{pname}.message" in helper:
                hits.append(fn.__qualname__)
    return hits


# ---------------------------------------------------------------- part 1: real map

def part_map():
    import bot as B
    from cricverse import slash_bridge as SB

    b = B.bot

    async def setup():
        from league.tournament_manager import TournamentCog
        await b.add_cog(TournamentCog(b))
        await importlib.import_module("cricverse.cogs.registry").add_prefix_cogs(b)
        before = {c.name for c in b.tree.get_commands()}
        try:
            groups, home = SB.add_slash_mirrors(b, home_guild_id=4242)
        except Exception as e:  # a missing command name lands here
            return before, None, None, e
        return before, groups, home, None

    before, groups, home, err = asyncio.run(setup())
    ok(err is None, f"the command map builds ({err!r})")
    if err is not None:
        return

    every = [(c, d, p) for g in groups + home for c, d, p in [(g, 1, None)] + list(walk(g))]
    ok(all(NAME_RE.match(c.name) for c, _, _ in every),
       "every slash name is lowercase, 1-32 characters")
    bad_desc = [c.qualified_name for c, _, _ in every if not 1 <= len(c.description) <= 100]
    ok(not bad_desc, f"every description is 1-100 characters ({bad_desc})")
    big = [(g.qualified_name, len(g.commands)) for g, _, _ in every
           if isinstance(g, app_commands.Group) and len(g.commands) > 25]
    ok(not big, f"no group has more than 25 entries ({big})")
    ok(max(d for _, d, _ in every) <= 3, "groups nest at most one level")
    leaves = [c for c, _, _ in every if not isinstance(c, app_commands.Group)]
    ok(all(len(c.parameters) <= 25 for c in leaves), "no command has more than 25 options")

    top_global = b.tree.get_commands()
    ok(len(top_global) < 100 and len(top_global) <= 30,
       f"global top-level slash commands stay well under 100 ({len(top_global)})")
    ok(not ({g.name for g in groups} & before), "no new group takes an existing slash name")
    ok(not any(g.name in {c.name for c in top_global} for g in home),
       "owner tools are not global")
    guild_cmds = b.tree.get_commands(guild=discord.Object(id=4242))
    ok({g.name for g in home} <= {c.name for c in guild_cmds} and home,
       "owner tools are registered in the home guild")
    for name in ("server", "owner"):
        g = next((x for x in groups + home if x.name == name), None)
        ok(g is not None and g.default_permissions is not None
           and g.default_permissions.administrator,
           f"/{name} is hidden from non-administrators by default")

    wrapped = [c.wrapped for c in leaves]
    var = [w.name for w in wrapped
           if any(p.kind is p.VAR_POSITIONAL for p in inspect.signature(w.callback).parameters.values())]
    ok(not var, f"no mapped command takes *args ({var})")
    msg = sorted({h for w in wrapped for h in reads_message(w.callback)})
    ok(not msg, f"no mapped command reads the invoking message ({msg})")
    dead = [c.prefix_name for c in leaves if b.get_command(c.prefix_name) is None]
    ok(not dead, f"every mirror points at a live prefix command ({dead})")
    ok(all(b.get_command(c.prefix_name).qualified_name == c.prefix_name for c in leaves)
       and b.get_command("career").name == "chelp",
       "prefix commands keep their names and aliases (`cv career` is still the career guide)")

    expect = {"career profile": "profile", "career coins daily": "daily",
              "career lobby create": "create_match", "draft wins": "draft lb",
              "team save": "saveteam", "game live": "livematches",
              "stats global": "globalstats", "server log_channel": "set_log_channel",
              "owner memstats": "memstats"}
    names = {c.qualified_name: c.prefix_name for c in leaves}
    wrong = {k: names.get(k) for k, v in expect.items() if names.get(k) != v}
    ok(not wrong, f"slash names point at the right prefix commands ({wrong})")

    # A second build must not fail on the prefix callbacks it already wrapped.
    again = SB.build_group(b, "stats", *SB.GLOBAL_GROUPS["stats"])
    ok(again.name == "stats" and len(again.commands) == len(SB.GLOBAL_GROUPS["stats"][1]),
       "a group can be built twice from the same commands")


# ---------------------------------------------------------------- part 2: toy cog

class FakeMsg:
    _next = 1000

    def __init__(self, channel, origin, interaction_id=None, content=None):
        FakeMsg._next += 1
        self.id = FakeMsg._next
        self.channel = channel
        self.origin = origin
        self.content = content
        self.author = SimpleNamespace(id=999, bot=True)
        self.interaction_metadata = (SimpleNamespace(id=interaction_id)
                                     if interaction_id is not None else None)


class FakeChannel:
    def __init__(self, bot, log):
        self.id = 77
        self.guild = None
        self.bot = bot
        self.log = log

    def _gateway(self, m):
        # The MESSAGE_CREATE for a sent message arrives a moment after the send.
        asyncio.get_running_loop().call_later(0.01, self.bot.dispatch, "message", m)

    async def send(self, content=None, **kw):
        self.log.append(("channel", content, tuple(sorted(k for k, v in kw.items() if v is not None))))
        m = FakeMsg(self, "channel", content=content)
        self._gateway(m)
        return m

    async def fetch_message(self, mid):
        self.log.append(("fetch",))
        m = FakeMsg(self, "copy")
        m.id = mid
        return m


class FakeResponse:
    def __init__(self, inter):
        self.inter = inter
        self.done = False

    def is_done(self):
        return self.done

    async def send_message(self, content=None, **kw):
        assert not self.done, "answered twice"
        self.done = True
        eph = kw.get("ephemeral", False)
        self.inter.log.append(("respond", content, eph))
        self.inter.channel._gateway(FakeMsg(self.inter.channel, "response", self.inter.id))
        return SimpleNamespace(resource=None)

    async def defer(self, *, ephemeral=False, thinking=False):
        assert not self.done, "answered twice"
        self.done = True
        self.inter.log.append(("defer", ephemeral))
        # the "thinking..." placeholder is a message too
        self.inter.channel._gateway(FakeMsg(self.inter.channel, "placeholder", self.inter.id))


class FakeFollowup:
    def __init__(self, inter):
        self.inter = inter

    async def send(self, content=None, **kw):
        self.inter.log.append(("followup", content, kw.get("ephemeral", False)))
        return FakeMsg(self.inter.channel, "followup", self.inter.id)


class FakeNamespace:
    def __init__(self, **values):
        self.__dict__.update(values)

    def __iter__(self):
        return iter(self.__dict__.items())


class FakeInteraction:
    _next = 500

    def __init__(self, bot, command, log, expired=False, **values):
        FakeInteraction._next += 1
        self.id = FakeInteraction._next
        self.client = bot
        self.command = command
        self.data = {"type": 1}
        self.message = None
        self.log = log
        self.channel = FakeChannel(bot, log)
        self.channel_id = self.channel.id
        self.guild_id = None
        self._state = bot._connection
        self.user = SimpleNamespace(id=5, bot=False, name="user")
        self.namespace = FakeNamespace(**values)
        self.command_failed = False
        self.response = FakeResponse(self)
        self.followup = FakeFollowup(self)
        self.expired = expired

    def is_expired(self):
        return self.expired

    async def original_response(self):
        return FakeMsg(self.channel, "response", self.id)

    async def delete_original_response(self):
        self.log.append(("delete_original",))


class Toy(commands.Cog):
    def __init__(self):
        self.got = {}

    @commands.command(name="echo", help="Say a word some times.")
    async def echo(self, ctx, word: str, times: int = 1):
        self.got["first"] = await ctx.send(word * times)
        await ctx.send("second")

    @commands.command(name="slow", help="Think, then answer.")
    async def slow(self, ctx):
        await asyncio.sleep(0.15)
        await ctx.send("late")

    @commands.command(name="chan", help="Post straight to the channel.")
    async def chan(self, ctx):
        await ctx.channel.send("posted")
        await asyncio.sleep(0.15)

    @commands.command(name="chanlate", help="Think, then post straight to the channel.")
    async def chanlate(self, ctx):
        await asyncio.sleep(0.1)
        await ctx.channel.send("posted")
        await asyncio.sleep(0.1)

    @commands.command(name="quiet", help="Do nothing visible.")
    async def quiet(self, ctx):
        return None

    @commands.command(name="boom", help="Fail.")
    async def boom(self, ctx):
        raise commands.BadArgument("nope")

    @commands.command(name="rest", help="Take the rest of the line.")
    async def rest(self, ctx, *, text: str):
        await ctx.send(text)

    @commands.command(name="secret", help="Answer only the invoker.")
    async def secret(self, ctx):
        await ctx.send("secret", ephemeral=True)

    @commands.command(name="busy", help="Show typing, then answer.")
    async def busy(self, ctx):
        async with ctx.typing():
            await asyncio.sleep(0.01)
        await ctx.send("x")
        await asyncio.sleep(0.1)

    @commands.command(name="reply", help="Reply to the invoking message.")
    async def reply(self, ctx):
        await ctx.send("a")
        await ctx.send("b", reference=ctx.message, mention_author=False)

    @commands.Cog.listener()
    async def on_command_error(self, ctx, error):
        await ctx.send(f"error: {error}")


def part_toy():
    from cricverse import slash_bridge as SB

    SB.DEFER_AFTER = 0.05
    SB.FAILED_GRACE = 0.05

    class ToyBot(SB.SlashBridgeMixin, commands.Bot):
        pass

    async def scenario(name, expired=False, **values):
        bot = ToyBot(command_prefix="cv ", intents=discord.Intents.none())
        await bot._async_setup_hook()
        bot._connection.user = SimpleNamespace(id=999)
        cog = Toy()
        await bot.add_cog(cog)
        group = SB.build_group(bot, "toy", "Toy commands", {n: n for n in (
            "echo", "slow", "chan", "chanlate", "quiet", "boom", "rest", "secret", "busy", "reply")})
        app = group.get_command(name)
        log = []
        inter = FakeInteraction(bot, app, log, expired=expired, **values)
        await app._invoke_with_namespace(inter, inter.namespace)
        ctx = inter._baton
        await asyncio.wait_for(ctx.finish_task, 2)
        await asyncio.sleep(0.05)
        return [e[:2] if e[0] in ("channel",) else e for e in log], cog, ctx, log

    log, cog, ctx, raw = asyncio.run(scenario("echo", word="hi", times=2))
    ok(isinstance(ctx, SB.SlashContext), "a bridged command runs with a SlashContext")
    ok(log == [("respond", "hihi", False), ("fetch",), ("channel", "second")],
       f"first send answers the interaction, the next goes to the channel ({log})")
    ok(getattr(cog.got.get("first"), "origin", None) == "copy",
       "the first send returns the channel copy, editable after 15 minutes")

    log, *_ = asyncio.run(scenario("slow"))
    ok(log == [("defer", False), ("followup", "late", False), ("fetch",)],
       f"a slow command is deferred in time and its send fills the placeholder ({log})")

    log, *_ = asyncio.run(scenario("chan"))
    ok(log == [("channel", "posted"), ("defer", True), ("delete_original",)],
       f"a command that posts in the channel is acknowledged without a reply ({log})")

    log, *_ = asyncio.run(scenario("chanlate"))
    ok(log == [("defer", False), ("channel", "posted"), ("delete_original",)],
       f"a channel post clears the thinking placeholder ({log})")

    log, *_ = asyncio.run(scenario("quiet"))
    ok(log == [("defer", True), ("delete_original",)],
       f"a command that sends nothing is still acknowledged ({log})")

    log, _, ctx, _ = asyncio.run(scenario("boom"))
    ok(log == [("respond", "error: nope", False), ("fetch",)],
       f"a command error is answered by the error handler ({log})")
    ok(ctx.command_failed, "the failed command is marked failed")

    log, *_ = asyncio.run(scenario("rest", text="a b c"))
    ok(log[:1] == [("respond", "a b c", False)], f"a keyword-only rest-of-line option arrives whole ({log})")

    log, *_ = asyncio.run(scenario("secret"))
    ok(log == [("respond", "secret", True)], f"an ephemeral send is not copied from the channel ({log})")

    log, *_ = asyncio.run(scenario("busy"))
    ok(log == [("defer", False), ("followup", "x", False), ("fetch",)],
       f"ctx.typing defers once; the timer does not defer again ({log})")

    log, _, _, raw = asyncio.run(scenario("reply"))
    ok(log == [("respond", "a", False), ("fetch",), ("channel", "b")]
       and "reference" not in raw[-1][2],
       f"a reply to the invoking message is posted without the reference ({raw})")

    log, *_ = asyncio.run(scenario("slow", expired=True))
    ok(log == [("channel", "late")], f"after the interaction expires sends go to the channel ({log})")


def part_sync():
    """Boot-time sync: global and home-guild commands are hashed separately, and only
    the side that changed is uploaded. Runs on the bot part 1 filled in."""
    import bot as B
    from cricverse import state as ST

    b = B.bot
    store = {"digest": None}
    synced = []
    guild_fails = {"on": False}

    async def fake_sync(*, guild=None):
        if guild is not None and guild_fails["on"]:
            raise discord.Forbidden(SimpleNamespace(status=403, reason="Forbidden"), "Missing Access")
        synced.append(guild.id if guild is not None else "global")
        return []

    saved = (ST.get_command_digest, ST.set_command_digest, ST.home_guild_id, b.tree.sync)
    ST.get_command_digest = lambda: store["digest"]
    ST.set_command_digest = lambda d: store.update(digest=d) or True
    ST.home_guild_id = lambda: 4242
    b.tree.sync = fake_sync
    try:
        def boot(force=False):
            synced.clear()
            status = asyncio.run(b._sync_commands_if_changed(force=force))
            return list(synced), status

        ok(boot()[0] == ["global", 4242], "first boot uploads global and home-guild commands")
        ok(boot()[0] == [], "a restart with the same commands uploads nothing")
        ok(boot(force=True)[0] == ["global", 4242], "cv sync forces both uploads")

        owner = b.tree.get_command("owner", guild=discord.Object(id=4242))
        old_desc = owner.description
        owner.description = "Owner tools (changed)"
        ok(boot()[0] == [4242], "changing only an owner tool re-uploads only the home guild")

        server = b.tree.get_command("server")
        SB_desc = server.description
        server.default_permissions = discord.Permissions(manage_guild=True)
        ok(boot()[0] == ["global"], "a default-permission change counts as a change")
        server.default_permissions = discord.Permissions(administrator=True)
        boot()

        owner.description = old_desc
        guild_fails["on"] = True
        got, status = boot()
        ok(got == [] and "home guild" not in status,
           f"a failed home-guild upload is reported, not raised ({status})")
        guild_fails["on"] = False
        ok(boot()[0] == [4242], "the failed home-guild upload is retried on the next boot")

        ST.home_guild_id = lambda: None
        ok(boot()[0] == [], "unsetting the home guild does not re-upload global commands")
        server.description = "Server settings (changed)"
        ok(boot()[0] == ["global"] and "|" not in store["digest"],
           "without a home guild only global commands are uploaded and hashed")
        server.description = SB_desc
    finally:
        ST.get_command_digest, ST.set_command_digest, ST.home_guild_id, b.tree.sync = saved


def main():
    print("part 1: command map")
    part_map()
    print("part 2: answering a slash invocation")
    part_toy()
    print("part 3: syncing commands at boot")
    part_sync()
    if FAIL:
        print(f"\n{FAIL} CHECK(S) FAILED, {PASS} passed")
        sys.exit(1)
    print(f"\nALL {PASS} CHECKS PASSED")


if __name__ == "__main__":
    main()
