"""Help embeds, the help navigator and /impact_player."""
import discord
from core.subscription_manager import get_auth_admins
from core.owners import OWNER_IDS
from cricverse.state import active_games, bot
from cricverse.models.match import CricketMatch
from cricverse.sim import swap_impact_player


# Help embeds

def _help_home_embed():
    e = discord.Embed(
        title="🏏 CricVerse",
        description="Cricket simulation bot — play matches, run tournaments, manage players.\n\nPick a category below to explore commands.",
        color=0x1D4ED8
    )
    e.add_field(name="🎮 Match Play",   value="Interactive & instant matches",   inline=True)
    e.add_field(name="🔍 Players",      value="Search & manage player database", inline=True)
    e.add_field(name="🏆 Tournament",   value="Create & run tournaments",        inline=True)
    e.add_field(
        name="⚡ Shortcut aliases",
        value=(
            "`cv m` · `cv em` · `cv sp` · `cv ap` · `cv up` · `cv dp` · `cv cd`\n"
            "`cv fs` · `cv fl` · `cv dc` · `cv scsv` · `cv sc` · `cv sut` · `cv sst`\n"
            "`cv tcl` · `cv slc` · `cv trc` · `cv aa` · `cvt` · `cv sq`\n"
            "-# All shortcuts use the same `cv` prefix"
        ),
        inline=False
    )
    e.add_field(
        name="/ Slash commands",
        value="`/career` · `/team` · `/draft` · `/game` · `/stats` · `/server` · `/tournament`\n"
              "-# Same commands as `cv`, grouped. Type `/` to browse.",
        inline=False
    )
    e.set_footer(text="cv help <command>  for detailed prefix command usage  ·  cvt = cv tournament")
    return e

def _help_match_embed():
    e = discord.Embed(title="🎮 Match Play", color=discord.Color.green())
    e.add_field(name="/match [@opponent]  ·  `cv match`  ·  `cv m`",  value="Start an interactive match vs a user, or leave blank to play vs AI.", inline=False)
    e.add_field(name="/simulatematch",                                  value="Instantly simulate a full match — pick teams, format and conditions.", inline=False)
    e.add_field(name="`cv testplayer`  ·  `cv tp`",                    value="Test up to **22 players** in a live match: paste all the names at once. 1-11 join a balanced XI vs a Weak/Balanced/Tough net side; 12-22 split into two even Test XIs that play each other. Engine picks the batting order — `Virat Kohli 3` **pins him to bat #3**. Then the normal pitch → toss → match flow runs.\n-# Player tests don't use your daily match allowance or global match totals.", inline=False)
    e.add_field(name="TEST format in /match",                           value="Select 'TEST (90 overs)' in the format dropdown to play a 5-day Test with session/innings/full-match modes.", inline=False)
    e.add_field(name="/impactplayer",                                   value="During an active match, swap in your Impact Player (if rule is on).", inline=False)
    e.add_field(name="`cv verbose`  ·  `cv vb`",                       value="During a 🎬 Ball-by-Ball broadcast: finishes the current over ball-by-ball, then sims the **rest of the match** in verbose (one card per over). Tournament stats & results record as normal.", inline=False)
    e.add_field(name="`cv over`  ·  `cv oc`",                          value="During a 📋 Verbose or 🎬 Ball-by-Ball sim: finishes the over being bowled, shows its **over card**, then stops before the next over and re-opens the **Over Hub** — so you can take back control mid-innings and pick how the next over is played.", inline=False)
    e.add_field(name="`cv resume`  ·  `cv forcehub`",                  value="Match stuck with no buttons (Discord hiccup ate the prompt)? Re-shows the lost over hub / bowler pick / next-batter prompt — no progress is lost.", inline=False)
    e.add_field(name="/endmatch  ·  `cv endmatch`  ·  `cv em`",       value="Force-cancel the current match or setup in this channel.", inline=False)
    e.add_field(name="/my_tier",                                        value="Check your subscription tier and remaining daily match limits.", inline=False)
    e.set_footer(text="Slash commands work from anywhere  ·  cv / cv<shortcut> need the cv prefix")
    return e

def _help_players_embed(is_admin: bool):
    e = discord.Embed(title="🔍 Players & Database", color=discord.Color.blue())
    e.add_field(name="/searchplayer <name>  ·  `cv sp`", value="Search for a player — shows their role.", inline=False)
    e.add_field(name="/playerlist  ·  `cv playerlist`  ·  `cv pl`", value="Download the full player database as a .txt file — names only, grouped by tier, shuffled within each tier.", inline=False)
    e.add_field(name="`cv playerlistcompact`  ·  `cv pla`", value="Same tier-grouped list, but names are comma-separated within each tier (compact).", inline=False)
    e.add_field(name="📋 How to enter Playing XI",        value="When prompted during a match, paste 11 player names (one per line). Names must match the database exactly.", inline=False)
    e.add_field(name="🏟️ Pitch & Weather Conditions",    value="15 pitch types · 10 weather conditions — each affects pace, spin and batting differently across T20 and ODI.", inline=False)
    if is_admin:
        e.add_field(name="​", value="─── **Admin — DB Management** ───", inline=False)
        e.add_field(name="/addplayer  ·  `cv ap`",            value="Add a player: name & ratings modal → then role & archetype dropdowns.", inline=False)
        e.add_field(name="`cv importplayers`  ·  `cv bap`",   value="Bulk-add players from pasted or attached CSV (`Name,Bat,Bowl,Role,Archetype`) — preview & confirm before it commits.", inline=False)
        e.add_field(name="/updateplayer <name>  ·  `cv up`",  value="Edit an existing player — all fields pre-filled, change only what you need.", inline=False)
        e.add_field(name="`cv deleteplayer`  ·  `cv dp`",     value="Remove a player from the database.", inline=False)
        e.add_field(name="`cv cleanduplicates`  ·  `cv cd`",  value="Remove duplicate entries from the database.", inline=False)
        e.add_field(name="`cv set_update_channel`  ·  `cv suc`", value="Set this channel as the public player-update feed — everyone sees buffs, nerfs and new players (no ratings).", inline=False)
    return e

def _help_tournament_embed():
    e = discord.Embed(title="🏆 Tournament", color=discord.Color.gold())
    e.description = "All commands: **`cv tournament <cmd>`** · shortcut **`cvt <cmd>`** · group alias **`cv t <cmd>`**"
    e.add_field(name="👁️ View",
        value=("`status` · `standings` · `groups` · `leaderboard <category>`\n"
               "`squad [team]`  ·  shortcut: **`cv squad`** / **`cv sq`**\n"
               "`player_stats <player>` (alias `ps`) · `match_scorecard <id>`"),
        inline=False)
    e.add_field(name="🏏 Play",
        value=("`submit_squad` · `next_match` · `play <id>` · `play_next`\n"
               "`simulate_all`  ·  alias: **`simall`** — [Owner] instantly sim all pending matches"),
        inline=False)
    e.add_field(name="⚙️ Manage",
        value=("`create <name> <format>` · `add_team <name> @owner` · `start`\n"
               "`set_theme` · `set_team_color` · `set_team_logo` · `set_schedule`\n"
               "`generate_knockouts` · `generate_finals`/`gf` · `force_delete`"),
        inline=False)
    e.add_field(name="🔧 Schedule / Dev",
        value=("`admin_restore_schedule` · `admin_force_restore_schedule`\n"
               "`dev_setup` — [Owner] fill squads & auto-start for testing"),
        inline=False)
    e.add_field(name="📊 Leaderboard categories",
        value="`runs` · `wickets` · `sr` · `bat_avg` · `fours` · `sixes` · `fifties` · `hundreds` · `econ` · `bowl_avg` · `mvp`",
        inline=False)
    e.set_footer(text="cvt help  for full argument details on any tournament subcommand")
    return e

def _help_admin_embed():
    e = discord.Embed(title="🛡️ Admin Commands", color=discord.Color.red())
    e.add_field(name="Channel Controls",
        value=("`cv toggle_channel_lock`  ·  `cv tcl` — lock/unlock matches in this channel\n"
               "`cv set_log_channel`  ·  `cv slc` — set/unset this channel as match log\n"
               "`cv set_update_channel`  ·  `cv suc` — public buff/nerf feed for player updates\n"
               "`cv toggle_ratings_channel`  ·  `cv trc` — toggle rating visibility here"),
        inline=False)
    e.add_field(name="Tournament Admin",
        value=("`cvt add_manager @user` · `cvt remove_team` · `cvt replace_player`\n"
               "`cvt force_result <id> ...` · `cvt admin_record_result` · `cvt force_delete`\n"
               "`cvt admin_restore_schedule` · `cvt admin_force_restore_schedule`\n"
               "`cvt set_team_color` · `cvt set_team_logo`"),
        inline=False)
    e.set_footer(text="Player DB commands are in the 🔍 Players section")
    return e

def _help_owner_embed():
    e = discord.Embed(title="👑 Owner Commands", color=discord.Color.purple())
    e.add_field(name="Cache",
        value=("`cv force_sync`  ·  `cv fs` — save cache to MongoDB\n"
               "`cv force_load`  ·  `cv fl` — reload cache from MongoDB\n"
               "`cv dump_cache`  ·  `cv dc` — export tournament cache as JSON\n"
               "`cv sync_csv`  ·  `cv scsv` — import players from CSV"),
        inline=False)
    e.add_field(name="Match Counters",
        value=("`cv counts`  ·  `cv matchcounts` — show total matches played per format\n"
               "`cv setcount <format> <n>`  ·  `cv sc` — manually set a format's match counter"),
        inline=False)
    e.add_field(name="Subscriptions",
        value=("`/set_user_tier @user <tier>`  ·  `cv sut @user <tier>`\n"
               "`/set_server_tier <server_id> <tier>`  ·  `cv sst <id> <tier>`\n"
               "`cv subs`  ·  `cv list_subs` — list ALL active subs (user + server) with indexes\n"
               "`cv remove_sub <index>`  ·  `cv rsub` — remove a sub by its `cv subs` index\n"
               "`cv authadmin @user`  ·  `cv aa` — toggle admin access"),
        inline=False)
    e.add_field(name="Tournament Owner",
        value=("`cvt simulate_all`  ·  `cvt simall` — instantly sim all pending matches\n"
               "`cvt dev_setup` — fill squads with random players & auto-start (testing)\n"
               "`cvt set_schedule` — set a custom fixture order"),
        inline=False)
    e.add_field(name="User Tiers",   value="`Basic` · `Standard` · `Single` · `Server Pro` · `Career Beta` · `None`", inline=True)
    e.add_field(name="Server Tiers", value="`Bronze` · `Silver` · `Gold` · `Diamond` · `None`",       inline=True)
    return e

# Help navigation view

class HelpNavigator(discord.ui.View):
    _PAGES = {"home": _help_home_embed, "match": _help_match_embed,
              "tournament": _help_tournament_embed, "admin": _help_admin_embed, "owner": _help_owner_embed}

    def __init__(self, user_id: int, is_admin: bool, is_owner: bool, page: str = "home"):
        super().__init__(timeout=180)
        self._user     = user_id
        self._is_admin = is_admin
        self._is_owner = is_owner
        self._page     = page
        if is_admin or is_owner:
            b = discord.ui.Button(label="🛡️ Admin", style=discord.ButtonStyle.danger, row=1)
            b.callback = self._admin_cb
            self.add_item(b)
        if is_owner:
            b = discord.ui.Button(label="👑 Owner", style=discord.ButtonStyle.danger, row=1)
            b.callback = self._owner_cb
            self.add_item(b)
        self._sync_disabled()

    def _sync_disabled(self):
        label_map = {"🏠 Home": "home", "🎮 Match": "match", "🔍 Players": "players",
                     "🏆 Tournament": "tournament", "🛡️ Admin": "admin", "👑 Owner": "owner"}
        for item in self.children:
            if isinstance(item, discord.ui.Button):
                item.disabled = (label_map.get(item.label) == self._page)

    def _current_embed(self):
        if self._page == "players":
            return _help_players_embed(self._is_admin)
        fn = self._PAGES.get(self._page, _help_home_embed)
        return fn()

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self._user:
            await interaction.response.send_message("Not your help menu.", ephemeral=True)
            return False
        return True

    async def _goto(self, interaction: discord.Interaction, page: str):
        self._page = page
        self._sync_disabled()
        await interaction.response.edit_message(embed=self._current_embed(), view=self)

    @discord.ui.button(label="🏠 Home",        style=discord.ButtonStyle.secondary, row=0, disabled=True)
    async def home_btn(self, interaction, _):    await self._goto(interaction, "home")

    @discord.ui.button(label="🎮 Match",        style=discord.ButtonStyle.primary, row=0)
    async def match_btn(self, interaction, _):   await self._goto(interaction, "match")

    @discord.ui.button(label="🔍 Players",      style=discord.ButtonStyle.primary, row=0)
    async def players_btn(self, interaction, _): await self._goto(interaction, "players")

    @discord.ui.button(label="🏆 Tournament",   style=discord.ButtonStyle.primary, row=0)
    async def tourn_btn(self, interaction, _):   await self._goto(interaction, "tournament")

    async def _admin_cb(self, interaction):      await self._goto(interaction, "admin")
    async def _owner_cb(self, interaction):      await self._goto(interaction, "owner")

@bot.tree.command(name="help", description="Show CricVerse commands and how to use them.")
async def help_cmd(interaction: discord.Interaction):
    is_owner = interaction.user.id in OWNER_IDS
    is_admin = is_owner or str(interaction.user.id) in get_auth_admins()
    view = HelpNavigator(interaction.user.id, is_admin, is_owner)
    await interaction.response.send_message(embed=_help_home_embed(), view=view, ephemeral=True)

class ImpactPlayerSelectView(discord.ui.View):
    def __init__(self, match: CricketMatch, team_id: int):
        super().__init__(timeout=120)
        self.match = match
        self.team_id = team_id
        self.team = match.team1 if team_id == 1 else match.team2
        self.subs = match.t1_subs if team_id == 1 else match.t2_subs
        
        out_opts = []
        for p in self.team["players"]:
            if len(out_opts) < 25:
                inn = self.match.current_innings
                if inn:
                    if inn.batting_team["name"] == self.team["name"]:
                        curr_strikers = [inn.batting_team["players"][inn.current_striker_idx]["name"], inn.batting_team["players"][inn.current_non_striker_idx]["name"]]
                        if p["name"] in curr_strikers: continue
                    if inn.bowling_team["name"] == self.team["name"]:
                        if inn.current_bowler and p["name"] == inn.current_bowler["name"]: continue
                out_opts.append(discord.SelectOption(label=f"OUT: {p['name']}", value=p["name"]))
                
        in_opts = []
        for p in self.subs:
            role_short = p["role"].split("_")[0]
            in_opts.append(discord.SelectOption(label=f"IN: {p['name']} ({role_short})", value=p["name"]))
            
        self.select_out = discord.ui.Select(placeholder="Player to swap OUT...", options=out_opts, custom_id="out")
        self.select_in = discord.ui.Select(placeholder="Player to bring IN...", options=in_opts, custom_id="in")
        self.select_out.callback = self.cb
        self.select_in.callback = self.cb
        self.add_item(self.select_out)
        self.add_item(self.select_in)
        
        self.btn = discord.ui.Button(label="Confirm Swap", style=discord.ButtonStyle.success, disabled=True)
        self.btn.callback = self.confirm_cb
        self.add_item(self.btn)
        
    async def cb(self, interaction: discord.Interaction):
        if self.select_out.values and self.select_in.values:
            self.btn.disabled = False
        await interaction.response.edit_message(view=self)
        
    async def confirm_cb(self, interaction: discord.Interaction):
        out_name = self.select_out.values[0]
        in_name = self.select_in.values[0]
        in_player = next(p for p in self.subs if p["name"] == in_name)
        team = self.match.team1 if self.team_id == 1 else self.match.team2
        swap_impact_player(self.match, self.team_id, out_name, in_player)
        await interaction.response.edit_message(content=f"✅ Swap confirmed!", view=None)
        await interaction.channel.send(
            f"🔄 **IMPACT PLAYER!** | **{team['name']}**\n"
            f"🚪 **OUT:** {out_name}\n"
            f"✅ **IN:** {in_name}"
        )

@bot.tree.command(name="impactplayer", description="Swap in your Impact Player during an active match.")
async def impact_player_cmd(interaction: discord.Interaction):
    channel_id = interaction.channel.id
    if channel_id not in active_games: return await interaction.response.send_message("❌ No active match in this channel.", ephemeral=True)
    match = active_games[channel_id]
    if not getattr(match, "impact_player", False): return await interaction.response.send_message("❌ Impact Player rule is not enabled for this match.", ephemeral=True)
    
    team_id = 1 if interaction.user.id == match.p1_id else (2 if interaction.user.id == match.p2_id else None)
    if not team_id: return await interaction.response.send_message("❌ You are not playing in this match.", ephemeral=True)
    
    if (team_id == 1 and getattr(match, "t1_impact_used", False)) or (team_id == 2 and getattr(match, "t2_impact_used", False)):
        return await interaction.response.send_message("❌ You have already used your Impact Player.", ephemeral=True)
        
    subs = match.t1_subs if team_id == 1 else match.t2_subs
    if not subs: return await interaction.response.send_message("❌ You have no subs available.", ephemeral=True)
        
    await interaction.response.send_message("🔄 **Select your Impact Player Swap:**", view=ImpactPlayerSelectView(match, team_id), ephemeral=True)
