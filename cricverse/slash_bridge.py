"""Slash versions of the everyday `cv` commands.

The prefix commands stay exactly as they are (`cv profile` keeps working). This module
builds grouped slash commands (`/career profile`) that run the *same* callbacks, using
discord.py's hybrid-command machinery: a `HybridCommand` wraps the prefix callback, a
`HybridAppCommand` turns its signature (str, int, discord.Member, a keyword-only "rest
of the line" string) into slash options, and the callback receives a `Context` built
from the interaction. Command bodies need no changes.

Converting the commands to `hybrid_command` in place was not an option: a hybrid group
renames the prefix command too (`/career daily` would turn `cv daily` into
`cv career daily`).

How a bridged invocation is answered (`SlashContext`):

* The first `ctx.send` answers the interaction. It returns a channel copy of that
  message, because interaction-token edits stop working after 15 minutes and some
  commands keep editing their reply for longer (live cards, lobbies).
* Later sends go to the channel as normal bot messages, exactly as with `cv`.
* A command still silent after `DEFER_AFTER` seconds is deferred ("thinking..."), so it
  never misses Discord's 3-second window.
* A command that posts straight to the channel (`ctx.channel.send`) or posts nothing
  does not leave the "thinking..." placeholder behind: it is removed.

Adding a mirror: put `"slash_name": "prefix command name"` in `GLOBAL_GROUPS` (or
`HOME_GROUPS` for owner tools). tools/slash_bridge_test.py checks the map against
Discord's limits and rejects commands that read the invoking message.
"""
from __future__ import annotations

import asyncio
import os
from typing import Dict, Optional, Tuple, Union

import discord
from discord import app_commands
from discord.ext import commands
from discord.ext.commands.hybrid import HybridAppCommand
from discord.utils import MISSING

# Seconds a command may stay silent before the interaction is deferred. Discord drops
# an interaction that is not answered within 3 seconds.
DEFER_AFTER = 1.5
# Seconds to wait, after a command failed, for the error handler to answer.
FAILED_GRACE = 1.0

# slash name -> prefix command name, or -> (description, {slash name: prefix name})
# for a subgroup. At most 25 entries per group.
Mapping = Dict[str, Union[str, Tuple[str, Dict[str, str]]]]

GLOBAL_GROUPS: Dict[str, Tuple[str, Mapping]] = {
    "career": ("Your CricVerse career", {
        "start": "start_career",
        "profile": "profile",
        "stats": "stats",
        "balance": "balance",
        "upgrade": "upgrade",
        "fielding": "fielding",
        "fitness": "fitness",
        "rest": "rest",
        "play": "play",
        "debut": "debut",
        "scenario": "scenario",
        "schedule": "schedule",
        "season": "season",
        "history": "history",
        "ladder": "ladder",
        "leaderboard": "leaderboard",
        "quests": "quests",
        "rename": "rename",
        "retire": "retire",
        "synctier": "synctier",
        "help": "chelp",
        "coins": ("Daily, weekly and monthly coin rewards", {
            "daily": "daily",
            "weekly": "weekly",
            "monthly": "monthly",
        }),
        "club": ("Clubs, offers and contracts", {
            "list": "clubs",
            "offers": "offers",
            "sign": "sign",
            "season": "clubseason",
        }),
        "lobby": ("Club match lobbies", {
            "create": "create_match",
            "join": "joinmatch",
            "leave": "leavematch",
            "show": "lobby",
            "start": "startmatch",
            "cancel": "cancelmatch",
            "swap": "swap",
            "addbot": "addbot",
        }),
    }),
    "draft": ("Head-to-head player drafts", {
        "start": "draft",
        "wins": "draft lb",
    }),
    "team": ("Saved teams", {
        "view": "team",
        "list": "teams",
        "save": "saveteam",
        "edit": "editteam",
        "delete": "deleteteam",
    }),
    "game": ("Running matches", {
        "over": "over",
        "verbose": "verbose",
        "resume": "resume",
        "live": "livematches",
        "testplayer": "testplayer",
    }),
    "stats": ("Records and conditions", {
        "conditions": "conditions",
        "counts": "counts",
        "global": "globalstats",
        "compact": "playerlistcompact",
    }),
    "server": ("Server settings (administrators)", {
        "log_channel": "set_log_channel",
        "update_channel": "set_update_channel",
    }),
}

# Owner tools: registered only in the home guild (CRICVERSE_HOME_GUILD_ID). The owner
# checks inside each command still apply; the administrator default only hides them.
HOME_GROUPS: Dict[str, Tuple[str, Mapping]] = {
    "owner": ("Owner tools", {
        "authadmin": "authadmin",
        "backup": "backup",
        "cleanduplicates": "cleanduplicates",
        "dump_cache": "dump_cache",
        "expiring_tiers": "expiring_tiers",
        "force_load": "force_load",
        "force_sync": "force_sync",
        "list_subs": "list_subs",
        "memstats": "memstats",
        "sratings": "sratings",
        "sync": "sync",
        "sync_csv": "sync_csv",
        "channel_lock": "toggle_channel_lock",
        "ratings_channel": "toggle_ratings_channel",
        "deleteplayer": "deleteplayer",
        "allratings": "allratings",
        "conditionsreset": "conditionsreset",
        "exportstats": "exportstats",
        "playerlistratings": "playerlistratings",
        "setcount": "setcount",
        "syncstats": "syncstats",
        "grant_premium": "grant_premium",
        "delete_career": "delete_career",
        "bestpitch": "bestpitch",
        "bestxi": "bestxi",
    }),
}

# Groups hidden from members without Administrator (server settings can still be
# re-opened per role in Server Settings > Integrations).
ADMIN_GROUPS = frozenset({"server", "owner"})

_BACKGROUND: set = set()


def _spawn(coro) -> asyncio.Task:
    task = asyncio.get_running_loop().create_task(coro)
    _BACKGROUND.add(task)
    task.add_done_callback(_BACKGROUND.discard)
    return task


def home_guild_id() -> Optional[int]:
    raw = os.environ.get("CRICVERSE_HOME_GUILD_ID", "").strip()
    return int(raw) if raw.isdigit() else None


# ------------------------------------------------------------------ answering

UNANSWERED, DEFERRED, ANSWERED, CLEARED = "unanswered", "deferred", "answered", "cleared"


class _SlashTyping:
    """`ctx.typing()` for a bridged command: defers the interaction (once)."""

    def __init__(self, ctx: "SlashContext", ephemeral: bool):
        self.ctx = ctx
        self.ephemeral = ephemeral

    def __await__(self):
        return self.ctx.defer(ephemeral=self.ephemeral).__await__()

    async def __aenter__(self):
        await self.ctx.defer(ephemeral=self.ephemeral)

    async def __aexit__(self, *exc):
        return None


class SlashContext(commands.Context):
    """Context for a bridged slash invocation. See the module docstring."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.slash_state = UNANSWERED
        self._slash_lock = asyncio.Lock()
        self._slash_ephemeral = False
        self._slash_changed = asyncio.Event()
        self._slash_tasks = []
        self.finish_task: Optional[asyncio.Task] = None

    @classmethod
    async def from_interaction(cls, interaction, /):
        ctx = await super().from_interaction(interaction)
        command = interaction.command
        # Usage hints in command bodies read `cv <name>`, which keeps working.
        ctx.prefix = "cv "
        prefix_name = getattr(command, "prefix_name", None)
        if prefix_name:
            ctx.invoked_with = prefix_name.split()[-1]
        ctx._slash_tasks = [_spawn(ctx._defer_later()), _spawn(ctx._watch_channel())]
        return ctx

    # -- state -------------------------------------------------------------

    def _live(self) -> bool:
        return self.interaction is not None and not self.interaction.is_expired()

    def _set(self, state: str) -> None:
        self.slash_state = state
        self._slash_changed.set()
        if state in (ANSWERED, CLEARED):
            for task in self._slash_tasks:
                if task is not asyncio.current_task():
                    task.cancel()

    async def _defer_later(self) -> None:
        await asyncio.sleep(DEFER_AFTER)
        await self.defer()

    async def _watch_channel(self) -> None:
        """Clear the placeholder once the command posts in the channel itself."""
        me = self.bot.user
        channel_id = getattr(self.channel, "id", None)
        inter_id = self.interaction.id

        def posted_here(m) -> bool:
            if me is None or m.author.id != me.id:
                return False
            if getattr(m.channel, "id", None) != channel_id:
                return False
            meta = getattr(m, "interaction_metadata", None)
            return meta is None or meta.id != inter_id

        await self.bot.wait_for("message", check=posted_here)
        await self._clear()

    async def _clear(self) -> None:
        """Acknowledge the interaction without leaving a reply behind."""
        async with self._slash_lock:
            state = self.slash_state
            if state not in (UNANSWERED, DEFERRED):
                return
            try:
                if self._live():
                    if state == UNANSWERED:
                        await self.interaction.response.defer(ephemeral=True)
                    await self.interaction.delete_original_response()
            except (discord.HTTPException, discord.InteractionResponded):
                pass
            self._set(CLEARED)

    async def _until_answered(self) -> None:
        while self.slash_state in (UNANSWERED, DEFERRED):
            self._slash_changed.clear()
            await self._slash_changed.wait()

    async def _finish(self) -> None:
        """Runs after the command returned (or failed)."""
        if self.command_failed and self.slash_state in (UNANSWERED, DEFERRED):
            # on_command_error runs as its own task; give it time to answer.
            try:
                await asyncio.wait_for(self._until_answered(), FAILED_GRACE)
            except asyncio.TimeoutError:
                pass
        await self._clear()
        for task in self._slash_tasks:
            task.cancel()

    # -- overrides -----------------------------------------------------------

    async def defer(self, *, ephemeral: bool = False) -> None:
        async with self._slash_lock:
            if self.slash_state != UNANSWERED or not self._live():
                return
            try:
                await self.interaction.response.defer(ephemeral=ephemeral)
            except discord.InteractionResponded:
                pass
            except discord.HTTPException:
                # The interaction is gone (answered too late): post in the channel.
                self._set(CLEARED)
                return
            self._slash_ephemeral = ephemeral
            self._set(DEFERRED)

    def typing(self, *, ephemeral: bool = False):
        if self.interaction is None:
            return super().typing(ephemeral=ephemeral)
        return _SlashTyping(self, ephemeral)

    async def send(self, content=None, **kwargs):
        ref = kwargs.get("reference")
        if ref is not None and getattr(ref, "id", None) == self.message.id:
            kwargs.pop("reference")  # the synthetic invoking message cannot be replied to
        ephemeral = bool(kwargs.get("ephemeral"))
        first = False
        msg = None
        async with self._slash_lock:
            if self._live() and (self.slash_state in (UNANSWERED, DEFERRED) or ephemeral):
                first = self.slash_state in (UNANSWERED, DEFERRED)
                try:
                    msg = await super().send(content, **kwargs)
                except discord.NotFound:
                    # Unknown interaction / webhook: fall back to the channel below.
                    self._set(CLEARED)
                    msg = None
                else:
                    if first:
                        self._set(ANSWERED)
        if msg is not None:
            if first and not ephemeral and not self._slash_ephemeral:
                msg = await self._channel_copy(msg)
            return msg
        kwargs.pop("ephemeral", None)
        return await self.channel.send(content, **kwargs)

    async def _channel_copy(self, msg):
        """The interaction reply as a normal channel message (editable by the bot
        token for as long as it exists). Falls back to the interaction message."""
        try:
            return await self.channel.fetch_message(msg.id)
        except (discord.HTTPException, AttributeError):
            return msg


# ------------------------------------------------------------------ building

class BridgeAppCommand(HybridAppCommand):
    """A slash command that runs a prefix command's callback."""

    def __init__(self, wrapped, name: str, prefix_name: str):
        super().__init__(wrapped, name=name)
        self.prefix_name = prefix_name

    def _copy_with(self, **kwargs):
        copy = super()._copy_with(**kwargs)
        copy.prefix_name = self.prefix_name
        return copy

    async def _do_call(self, ctx, params):
        # Raise exactly what the prefix path raises, so on_command_error sees the
        # same errors for `cv x` and `/group x`.
        try:
            return await self._callback(self.binding, ctx, **params)
        except commands.CommandError:
            raise
        except Exception as e:
            raise commands.CommandInvokeError(e) from e

    async def _invoke_with_namespace(self, interaction, namespace):
        try:
            return await super()._invoke_with_namespace(interaction, namespace)
        finally:
            ctx = getattr(interaction, "_baton", None)
            if isinstance(ctx, SlashContext) and ctx.finish_task is None:
                ctx.finish_task = _spawn(ctx._finish())


def _description(cmd: commands.Command) -> str:
    text = (cmd.short_doc or cmd.brief or "").strip()
    if not text:
        text = f"Same as cv {cmd.qualified_name}"
    return text if len(text) <= 100 else text[:99] + "…"


def mirror(bot: commands.Bot, slash_name: str, prefix_name: str) -> BridgeAppCommand:
    cmd = bot.get_command(prefix_name)
    if cmd is None:
        raise LookupError(f"slash mirror /{slash_name}: no prefix command `cv {prefix_name}`")
    hybrid = commands.HybridCommand(cmd.callback, name=cmd.name, description=_description(cmd),
                                    with_app_command=False)
    app = BridgeAppCommand(hybrid, name=slash_name, prefix_name=cmd.qualified_name)
    hybrid.app_command = app
    hybrid.cog = cmd.cog  # also binds the app command to the cog
    return app


def build_group(bot: commands.Bot, name: str, description: str, mapping: Mapping,
                *, admin: Optional[bool] = None) -> app_commands.Group:
    if admin is None:
        admin = name in ADMIN_GROUPS
    group = app_commands.Group(
        name=name, description=description, guild_only=True,
        default_permissions=discord.Permissions(administrator=True) if admin else None)
    for slash_name, target in mapping.items():
        if isinstance(target, tuple):
            sub_description, sub_mapping = target
            sub = app_commands.Group(name=slash_name, description=sub_description)
            for sub_name, prefix_name in sub_mapping.items():
                sub.add_command(mirror(bot, sub_name, prefix_name))
            group.add_command(sub)
        else:
            group.add_command(mirror(bot, slash_name, target))
    return group


def add_slash_mirrors(bot: commands.Bot, home_guild_id: Optional[int] = None):
    """Add the global groups to the tree, and the owner groups to the home guild when
    one is configured. Call after the prefix cogs are loaded. Returns both lists."""
    groups = [build_group(bot, name, desc, mapping) for name, (desc, mapping) in GLOBAL_GROUPS.items()]
    for group in groups:
        bot.tree.add_command(group)
    home = []
    if home_guild_id:
        guild = discord.Object(id=int(home_guild_id))
        home = [build_group(bot, name, desc, mapping) for name, (desc, mapping) in HOME_GROUPS.items()]
        for group in home:
            bot.tree.add_command(group, guild=guild)
    return groups, home


class SlashBridgeMixin:
    """Mix into the bot class: bridged slash commands get a `SlashContext`."""

    async def get_context(self, origin, /, *, cls=MISSING):
        if cls is MISSING and not isinstance(origin, discord.Message) \
                and isinstance(getattr(origin, "command", None), BridgeAppCommand):
            return await SlashContext.from_interaction(origin)
        return await super().get_context(origin, cls=cls)
