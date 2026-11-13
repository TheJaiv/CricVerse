"""Owner slash commands, the help command class, draft view and CSV sync view."""
import discord
from discord import app_commands
from discord.ext import commands
from core.subscription_manager import (
    update_user_tier, update_server_tier, get_auth_admins, add_players_bulk, record_draft_pvp,
    record_draft_ai,
)
from core.owners import OWNER_IDS
from cricverse.state import bot
from cricverse.help import HelpNavigator, _help_home_embed
from cricverse.admin_db import log_db_update



# ---- OWNER SLASH COMMANDS (dropdown-based) ----

@bot.tree.command(name="set_user_tier", description="[OWNER] Assign a subscription tier to a user.")
@app_commands.choices(tier=[
    app_commands.Choice(name="Basic (1 Sim/Day | T20/ODI)", value="Basic"),
    app_commands.Choice(name="Standard (1 Sim/Day | All)", value="Standard"),
    app_commands.Choice(name="Single (1 Match Consumable)", value="Single"),
    app_commands.Choice(name="Server Pro (Unlimited on Silver/Diamond)", value="Server Pro"),
    app_commands.Choice(name="Career Beta (Career Mode Access)", value="Career Beta"),
    app_commands.Choice(name="None (Remove)", value="None")
])
@app_commands.describe(days="Optional: auto-remove the tier after this many days (0/blank = permanent).")
async def set_user_tier_cmd(interaction: discord.Interaction, user: discord.Member, tier: app_commands.Choice[str], days: int = 0):
    if interaction.user.id not in OWNER_IDS:
        return await interaction.response.send_message("❌ Owner only.", ephemeral=True)
    msg = update_user_tier(str(user.id), tier.value, tier.name, user.mention, days=days)
    await interaction.response.send_message(msg, ephemeral=True)

@bot.tree.command(name="set_server_tier", description="[OWNER] Assign a subscription tier to a server.")
@app_commands.choices(tier=[
    app_commands.Choice(name="Bronze (10 Sims/Day | All)", value="Bronze"),
    app_commands.Choice(name="Silver (Unlimited | All)", value="Silver"),
    app_commands.Choice(name="Gold (Tournament Only)", value="Gold"),
    app_commands.Choice(name="Diamond (Unlimited + Tournament)", value="Diamond"),
    app_commands.Choice(name="None (Remove)", value="None")
])
@app_commands.describe(days="Optional: auto-remove the tier after this many days (0/blank = permanent).")
async def set_server_tier_cmd(interaction: discord.Interaction, server_id: str, tier: app_commands.Choice[str], days: int = 0):
    if interaction.user.id not in OWNER_IDS:
        return await interaction.response.send_message("❌ Owner only.", ephemeral=True)
    msg = update_server_tier(server_id, tier.value, tier.name, days=days)
    await interaction.response.send_message(msg, ephemeral=True)

# ---- Prefix commands & cog ----

def to_bool(value: str) -> bool:
    return value.lower() in ['true', '1', 't', 'y', 'yes']

class CustomHelpCommand(commands.HelpCommand):
    def get_command_signature(self, command):
        usage = command.help.split("Usage: ")[1] if command.help and "Usage: " in command.help else command.name
        return f'`{self.context.prefix}{usage}`'

    async def send_bot_help(self, mapping):
        is_owner = self.context.author.id in OWNER_IDS
        is_admin = is_owner or str(self.context.author.id) in get_auth_admins()
        view = HelpNavigator(self.context.author.id, is_admin, is_owner)
        await self.get_destination().send(embed=_help_home_embed(), view=view)

    async def send_command_help(self, command):
        embed = discord.Embed(title=f"Help: `{command.name}`", color=discord.Color.green())
        help_text = command.help or "No description provided."
        usage = help_text.splitlines()[1] if help_text and "Usage:" in help_text else f"{self.context.prefix}{command.name} [arguments...]"
        embed.add_field(name="Description", value=help_text.splitlines()[0], inline=False)
        embed.add_field(name="Usage", value=f"`{usage}`", inline=False)
        await self.get_destination().send(embed=embed)

    async def send_group_help(self, group):
        embed = discord.Embed(title=f"Help: `{group.name}`", color=discord.Color.gold())
        embed.description = group.help or "No description provided."
        
        sub_cmds = []
        for cmd in sorted(group.commands, key=lambda x: x.name):
            usage = cmd.help.split("Usage: ")[1] if cmd.help and "Usage: " in cmd.help else f"{group.name} {cmd.name}"
            sub_cmds.append(f"**`{self.context.prefix}{usage}`**\n{cmd.help.splitlines()[0]}")
        
        if sub_cmds:
            embed.add_field(name="Subcommands", value="\n".join(sub_cmds), inline=False)
        await self.get_destination().send(embed=embed)


_AI_TEAM_NAMES = ["The Machines", "Cyber XI", "Bot Brigade", "Neural Knights", "Silicon Stars", "Algo Allstars"]

class DraftModeView(discord.ui.View):
    """Host picks the player pool tier before a draft. OVR caps are never shown."""
    def __init__(self, host_id):
        super().__init__(timeout=60)
        self.host_id = host_id
        self.mode = None

    async def interaction_check(self, interaction):
        if interaction.user.id != self.host_id:
            await interaction.response.send_message("Only the host picks the pool.", ephemeral=True)
            return False
        return True

    async def _choose(self, interaction, mode, label):
        self.mode = mode
        await interaction.response.edit_message(content=f"🎚️ Pool locked: **{label}**.", view=None)
        self.stop()

    @discord.ui.button(label="Legends", style=discord.ButtonStyle.success, emoji="👑")
    async def legends(self, interaction, button):
        await self._choose(interaction, "legends", "Legends")

    @discord.ui.button(label="Greats", style=discord.ButtonStyle.primary, emoji="⭐")
    async def greats(self, interaction, button):
        await self._choose(interaction, "greats", "Greats")

    @discord.ui.button(label="Youngsters", style=discord.ButtonStyle.secondary, emoji="🌱")
    async def youngsters(self, interaction, button):
        await self._choose(interaction, "youngsters", "Youngsters")


async def _record_draft_result(channel, match):
    """On a draft match's finish, record the win - PvP to the leaderboard, vs-AI separately."""
    inn1, inn2 = match.innings1, match.innings2
    target = getattr(match, "target", inn1.total_runs + 1)
    if getattr(match, "tiebreak_winner_name", None):
        win_name = match.tiebreak_winner_name
    elif inn2.total_runs >= target:
        win_name = inn2.batting_team["name"]
    elif inn2.total_runs == target - 1:
        win_name = None   # tie - but tournament/draft ties go to a Super Over, so rare
    else:
        win_name = inn1.batting_team["name"]
    if win_name is None:
        return

    host_id   = match.draft_host_id
    host_name = match.draft_host_name
    opp_id    = match.draft_opp_id        # None == vs AI
    opp_name  = match.draft_opp_name
    host_won  = (win_name == match.draft_host_team)

    if opp_id is None:
        record_draft_ai(host_id, host_name, host_won)
        verdict = (f"🏆 **{host_name}** beat the AI — vs-AI record updated."
                   if host_won else f"🤖 The **AI** won — {host_name}'s vs-AI record updated.")
    else:
        if host_won:
            record_draft_pvp(host_id, host_name, opp_id, opp_name); winner = host_name
        else:
            record_draft_pvp(opp_id, opp_name, host_id, host_name); winner = opp_name
        verdict = f"🏆 Draft win recorded for **{winner}**!"
    try:
        await channel.send(f"📋 **Draft Match Complete** — {verdict}\n-# See the table with `cvd lb`.")
    except Exception:
        pass


class CSVSyncConfirmView(discord.ui.View):
    """Admin confirmation for CSV-based player imports (`cv sync_csv` and
    `cv importplayers`) - previews the new players found in the CSV and lets the
    admin toggle any of them off before committing the import."""
    PAGE = 25   # Discord select menus cap at 25 options

    def __init__(self, ctx, new_players, title="📥 CSV Sync — Confirm Import", source="CSV Sync"):
        super().__init__(timeout=180)
        self.ctx = ctx
        self.players = new_players    # CSV order
        self.skipped = set()          # names toggled off the import
        self.page = 0
        self.message = None
        self._done = False
        self.title = title
        self.source = source
        self.update_ui()

    @property
    def pages(self):
        return (len(self.players) - 1) // self.PAGE + 1

    def _page_players(self):
        start = self.page * self.PAGE
        return self.players[start:start + self.PAGE]

    def build_embed(self):
        adding = len(self.players) - len(self.skipped)
        lines = []
        for p in self._page_players():
            mark = "⛔" if p["name"] in self.skipped else "✅"
            lines.append(f"{mark} **{p['name']}** — {p['role']} · Bat {p['bat']} / Bowl {p['bowl']}")
        e = discord.Embed(title=self.title,
                          description="\n".join(lines),
                          color=discord.Color.orange())
        footer = f"Adding {adding} of {len(self.players)} new players · pick from the menu to toggle off/on"
        if self.pages > 1:
            footer += f" · Page {self.page + 1}/{self.pages}"
        e.set_footer(text=footer)
        return e

    def update_ui(self):
        self.clear_items()
        opts = [discord.SelectOption(label=p["name"][:100],
                                     description=f"{p['role']} · Bat {p['bat']} / Bowl {p['bowl']}"[:100],
                                     value=p["name"],
                                     emoji="⛔" if p["name"] in self.skipped else "✅")
                for p in self._page_players()]
        sel = discord.ui.Select(placeholder="Pick players to toggle skip/add…",
                                options=opts, min_values=1, max_values=len(opts))
        sel.callback = self.toggle_cb
        self.add_item(sel)
        if self.pages > 1:
            prev = discord.ui.Button(label="◀", style=discord.ButtonStyle.secondary, disabled=self.page == 0)
            prev.callback = self.prev_cb
            self.add_item(prev)
            nxt = discord.ui.Button(label="▶", style=discord.ButtonStyle.secondary, disabled=self.page >= self.pages - 1)
            nxt.callback = self.next_cb
            self.add_item(nxt)
        adding = len(self.players) - len(self.skipped)
        conf = discord.ui.Button(label=f"Add {adding} Player{'s' if adding != 1 else ''}",
                                 style=discord.ButtonStyle.success, disabled=adding == 0)
        conf.callback = self.confirm_cb
        self.add_item(conf)
        cancel = discord.ui.Button(label="Cancel", style=discord.ButtonStyle.danger)
        cancel.callback = self.cancel_cb
        self.add_item(cancel)

    async def interaction_check(self, interaction: discord.Interaction):
        if interaction.user.id not in OWNER_IDS:
            await interaction.response.send_message("❌ Owner only.", ephemeral=True)
            return False
        return True

    # NOTE: named _rerender because discord.py's View defines a private _refresh(components)
    # that the gateway calls on every message edit - overriding it breaks the view store.
    async def _rerender(self, interaction):
        self.update_ui()
        await interaction.response.edit_message(embed=self.build_embed(), view=self)

    async def toggle_cb(self, interaction: discord.Interaction):
        for name in interaction.data["values"]:
            if name in self.skipped:
                self.skipped.discard(name)
            else:
                self.skipped.add(name)
        await self._rerender(interaction)

    async def prev_cb(self, interaction: discord.Interaction):
        self.page = max(0, self.page - 1)
        await self._rerender(interaction)

    async def next_cb(self, interaction: discord.Interaction):
        self.page = min(self.pages - 1, self.page + 1)
        await self._rerender(interaction)

    async def confirm_cb(self, interaction: discord.Interaction):
        if self._done:
            return
        self._done = True
        self.stop()
        chosen = [p for p in self.players if p["name"] not in self.skipped]
        added = add_players_bulk(chosen)
        skipped_n = len(self.players) - len(chosen)
        msg = f"✅ Sync complete! Added **{added}** new players."
        if skipped_n:
            msg += f" Skipped **{skipped_n}** (deselected)."
        await interaction.response.edit_message(content=msg, embed=None, view=None)
        if added > 0:
            await log_db_update(self.source, "Batch Import", self.ctx.author,
                                f"Added {added} new players from CSV ({skipped_n} deselected).")

    async def cancel_cb(self, interaction: discord.Interaction):
        if self._done:
            return
        self._done = True
        self.stop()
        await interaction.response.edit_message(content="❌ CSV sync cancelled — no players added.", embed=None, view=None)

    async def on_timeout(self):
        if self._done:
            return
        self._done = True
        try:
            await self.message.edit(content="⏳ CSV sync confirmation timed out — no players added.", embed=None, view=None)
        except Exception:
            pass
