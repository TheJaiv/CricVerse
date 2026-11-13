"""Match counters, the CricketBot class, the bot instance and live match registries."""
import discord
from discord import app_commands
from discord.ext import commands
import signal
import asyncio
import json
import hashlib
from core.subscription_manager import (
    get_command_digest, set_command_digest, get_match_counts, increment_match_count,
    set_match_count,
)



# Match counters (backed by MongoDB via subscription_manager)

def _increment_match_count(fmt: str) -> int:
    """Increment and return the new match number for the given format."""
    return increment_match_count(fmt)

def _set_match_count(fmt: str, n: int):
    set_match_count(fmt, n)

def _format_match_no_label(fmt: str) -> str:
    """Return 'T20-Match No 25' style label for the given format key."""
    c = get_match_counts()
    display = {"t20": "T20", "odi": "ODI", "test": "TEST"}.get(fmt, fmt.upper())
    return f"{display}-Match No {c.get(fmt, 0)}"

class CricketBot(commands.Bot):
    def __init__(self):
        intents = discord.Intents.default()
        intents.message_content = True
        intents.typing = False   # the bot never reads typing events; skip them on the gateway
        # max_messages=None: no message cache. Nothing here reads it (no reaction,
        # edit or delete listeners), and the default 1000 messages is pure RAM.
        super().__init__(command_prefix=commands.when_mentioned_or("cv ", "Cv ", "CV ", "cv", "Cv", "CV"), case_insensitive=True, intents=intents, help_command=None, max_messages=None)
    
    def _command_signature(self):
        """A stable fingerprint of everything Discord would receive from tree.sync().
        Changing a name, description, parameter or choice changes the hash; restarting
        with identical commands does not."""
        def describe(cmd):
            if isinstance(cmd, app_commands.Group):
                return {"g": cmd.name, "d": cmd.description,
                        "c": sorted((describe(c) for c in cmd.commands),
                                    key=lambda x: json.dumps(x, sort_keys=True))}
            params = [{"n": p.name, "d": p.description, "r": p.required,
                       "t": str(p.type),
                       "ch": [str(c.value) for c in (p.choices or [])]}
                      for p in getattr(cmd, "parameters", [])]
            return {"n": cmd.name, "d": cmd.description, "p": params}
        payload = sorted((describe(c) for c in self.tree.get_commands()),
                         key=lambda x: json.dumps(x, sort_keys=True))
        return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()

    async def _sync_commands_if_changed(self, force=False):
        """Global tree.sync() is one of the most rate-limited routes Discord exposes,
        and it used to run on EVERY boot - so a Render restart loop hammered it while
        uploading a command list that had not changed. Sync only on a real change (the
        last synced hash lives in Mongo, since Render wipes the disk). Returns a status
        string for `cv sync`."""
        try:
            digest = self._command_signature()
        except Exception as e:
            print(f"command signature failed ({e}) - syncing to be safe")
            await self.tree.sync()
            return "synced (could not fingerprint commands)"
        stored = None if force else await asyncio.to_thread(get_command_digest)
        if stored == digest and stored is not None:
            print("Slash commands unchanged - skipping global sync.")
            return "unchanged - no sync needed"
        await self.tree.sync()
        await asyncio.to_thread(set_command_digest, digest)
        why = "forced" if force else ("first run" if stored is None else "commands changed")
        print(f"Slash commands synchronized globally ({why}).")
        return f"synced ({why})"

    async def setup_hook(self):
        from league.tournament_manager import TournamentCog
        await self.add_cog(TournamentCog(self))
        
        await add_prefix_cogs(self)
        await self._sync_commands_if_changed()
        print("Prefix commands loaded.")

        # Catch Render's SIGTERM so the global stats file can be DM'd out before the
        # disk is wiped (no-op on platforms without unix signals, e.g. Windows).
        try:
            asyncio.get_running_loop().add_signal_handler(
                signal.SIGTERM, lambda: asyncio.create_task(_stats_shutdown_backup()))
        except (NotImplementedError, RuntimeError) as e:
            print(f"SIGTERM stats backup not hooked: {e}")

bot = CricketBot()
active_games = {}
active_setups = {}
active_test_matches = {}   # channel_id -> TestMatchObj
active_drafts = set()       # channel_ids with a draft pick-phase in progress
setup_states = {}           # channel_id -> MatchSetupState, kept ALIVE through the whole
                            # pre-match setup (format->impact->names->XI->verify->pitch) so
                            #  endmatch can mark state.cancelled and the setup views bail.
draft_tasks = {}            # channel_id -> asyncio.Task for the running draft (cancellable)
draft_players = {}          # channel_id -> (host_id, opp_id) - the pick phase has no match


def _bind_later_names():
    """Called by cricverse/__init__.py once every module has loaded: these
    names are defined in modules later in the load order."""
    global _stats_shutdown_backup, add_prefix_cogs
    from cricverse.lifecycle import _stats_shutdown_backup
    from cricverse.cogs.registry import add_prefix_cogs
