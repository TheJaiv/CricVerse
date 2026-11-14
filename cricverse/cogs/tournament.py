"""The tournament command group and squad shortcut."""
import discord
from discord.ext import commands
import random
import re
import difflib
import asyncio
from league.tournament_manager import (
    get_server_tournament, save_tournament, get_tournament_standings, _build_status_pages,
    _build_flat_pages, _build_ccodi_round_pages, _build_status_embed, TournamentStatusView,
    generate_t20wc_points_table, generate_t20wc_super8_table, T20StandingsView,
    generate_t20wc_knockouts_image, acl_generate_playoffs, acl_bracket_embed, _acl_get,
    _acl_try_advance, revert_tournament_match, rebuild_tournament_stats,
    repair_tournament_schedule, _tm_next_mid, owner_can_launch, build_team_fixtures_embed,
    assign_tournament_conditions, canonical_pitch, canonical_weather, ALL_PITCHES, ALL_WEATHER,
    TournamentLeaderboardView, build_player_stats_embed, find_player_in_tournament,
    PlayerStatsTeamSelectView, default_stadium_pool, get_stadium_pool, canonical_stadium,
    reroll_stadiums, DEFAULT_ACL_STADIUMS, SquadConfirmView, build_squad_confirm_embed,
    match_order_gate, MATCH_ORDER_LABELS, build_tournament_summary_embeds, ipl_try_advance,
    build_standings_message, compress_logo_bytes, sanitize_stored_logos, rename_team, EVENT_THEMES,
    event_theme, event_theme_key, generate_theme_points_table, is_test_match as _tm_is_test,
)
from league.custom_tournament import (
    CustomSetupView, custom_try_advance, build_custom_standings_message, custom_repair_schedule,
    adopt_league_as_custom, stage_letters as custom_stage_letters,
)
from league.rating_league import (
    RATING_CONFIG, is_rating_tournament, create_rating_tournament, create_open_match,
    rating_board_embed, rating_bracket_embed, generate_rating_playoffs, apply_tournament_boosts,
    apply_boost, BOOST_COST, BOOST_MAX_PER_PLAYER, BOOST_MAX_PER_TEAM,
)
from core.subscription_manager import (
    save_tournament_data_to_bin, get_all_players, get_tier_status, apply_server_overrides,
)
from core.owners import ADMIN_DISCORD_ID, OWNER_IDS
from cricverse.state import active_games
from cricverse.guards import _channel_busy_msg
from cricverse.sim import _build_tournament_sim_match, _test_innings_summary
from cricverse.render.scorecard import (
    build_stored_scorecard_embeds, extract_scorecard_players, reconstruct_scorecard_data,
)
from cricverse.render.full_scorecard import generate_scorecard_from_data
from cricverse.render.ccodi import generate_ccodi_scorecard_from_data
from cricverse.render.tbecs import generate_tbecs_scorecard_from_data
from cricverse.views.setup import _has_wk, format_xi_display, parse_pasted_roster, with_captain
from cricverse.players import _batting_order, _best_xi, _player_overall, resolve_default_xi
from cricverse.owner import to_bool
from cricverse.cogs.base import PrefixCogBase
from core.render_pool import run_render


class TournamentPrefixCog(PrefixCogBase):

    @commands.command(name="squad", aliases=["sq"], help="View a team's tournament squad.\nUsage: squad [team_name]")
    async def squad_shortcut(self, ctx, *, team_name: str = None):
        server_id = str(ctx.guild.id)
        tourney = get_server_tournament(server_id)
        if not tourney: return await ctx.send("❌ No tournament exists on this server.")

        if ctx.message.mentions:
            owner = ctx.message.mentions[0]
            team = next((t for t in tourney["teams"] if t.get("owner_id") == str(owner.id)), None)
            if not team: return await ctx.send(f"❌ {owner.mention} does not own a team in this tournament.")
        elif team_name:
            team = next((t for t in tourney["teams"] if t["name"].lower() == team_name.lower()), None)
            if not team: return await ctx.send(f"❌ Team '{team_name}' not found.")
        else:
            team = next((t for t in tourney["teams"] if t["owner_id"] == str(ctx.author.id)), None)
            if not team: return await ctx.send("❌ You do not own a team. Please specify a `team_name`.")

        if not team.get("squad"):
            return await ctx.send(f"❌ **{team['name']}** has not submitted their squad yet.")

        batters, wks, all_rounders, bowlers = [], [], [], []
        for p in team["squad"]:
            role = p["role"]
            if "WK" in role: wks.append(p)
            elif "All-Rounder" in role: all_rounders.append(p)
            elif "Bowler" in role: bowlers.append(p)
            else: batters.append(p)

        batters.sort(key=lambda x: x["bat"], reverse=True)
        wks.sort(key=lambda x: x["bat"], reverse=True)
        all_rounders.sort(key=lambda x: (x["bat"] + x["bowl"]), reverse=True)
        bowlers.sort(key=lambda x: x["bowl"], reverse=True)

        embed = discord.Embed(title=f"📋 Squad: {team['name']}", description=f"👤 **Owner:** <@{team['owner_id']}> | **Total Players:** {len(team['squad'])}", color=discord.Color.blue())

        def _fmt(p, cat):
            style = p["role"].split("_", 1)[1].replace("_", " ") if "_" in p["role"] else ""
            if p.get("injured"):
                sev = p.get("injury_matches_left", p.get("injury_severity", 1))
                inj = f" 🚑 *(misses next {sev} team match{'es' if sev > 1 else ''})*"
            else:
                inj = ""
            if cat == "bat":  return f"**{p['name']}** *(Batter)*{inj}"
            elif cat == "wk": return f"**{p['name']}** *(WK Batter)*{inj}"
            elif cat == "ar": return f"**{p['name']}** *({style} All-Rounder)*{inj}" if style else f"**{p['name']}** *(All-Rounder)*{inj}"
            else:             return f"**{p['name']}** *({style} Bowler)*{inj}" if style else f"**{p['name']}** *(Bowler)*{inj}"

        if batters: embed.add_field(name="🏏 Batters", value="\n".join([_fmt(p, "bat") for p in batters]), inline=False)
        if wks: embed.add_field(name="🧤 Wicket-Keepers", value="\n".join([_fmt(p, "wk") for p in wks]), inline=False)
        if all_rounders: embed.add_field(name="⚔️ All-Rounders", value="\n".join([_fmt(p, "ar") for p in all_rounders]), inline=False)
        if bowlers: embed.add_field(name="🎯 Bowlers", value="\n".join([_fmt(p, "bowl") for p in bowlers]), inline=False)

        await ctx.send(embed=embed)

    @commands.group(name="tournament", aliases=["t"], invoke_without_command=True, help="Main command for tournaments.\nUsage: tournament")
    async def tournament(self, ctx):
        await ctx.send_help(ctx.command)

    @tournament.command(name="create", help="[ADMIN] Create a new tournament.\nUsage: tournament create \"<name>\" <format> [event=roundrobin/double_rr/t20wc/acl] [impact_player=true/false] [injuries=true/false] [injury_tier=high/low] [order=random/schedule/round]")
    async def t_create(self, ctx, name: str, format_str: str, *options: str):
        kwargs = { 'impact_player': False, 'injuries': False, 'injury_tier': None, 'conditions': 'manual', 'match_order': 'random', 'stadium_mode': 'random' }
        event_map = {
            "roundrobin": "round_robin", "round_robin": "round_robin", "rr": "round_robin",
            "double": "double_round_robin", "double_rr": "double_round_robin", "drr": "double_round_robin",
            "double_roundrobin": "double_round_robin", "double_round_robin": "double_round_robin",
            "t20wc": "t20_world_cup", "t20_world_cup": "t20_world_cup", "worldcup": "t20_world_cup", "wc": "t20_world_cup",
            "acl": "acl",
            "ccodi": "ccodi",   # 10 teams · 2 groups of 5 · round-wise double RR · top-2 -> KO1/KO2 -> Q1/Eliminator -> Q2 -> Final
            "ipl": "ipl", "indian_premier_league": "ipl",   # 10 teams · 2 groups of 5 · 14 matches each · combined table · top-4 playoffs
            "custom": "custom",   # build-your-own format via the setup wizard
            "tbecs": "tbecs",   # 56 teams (54 + 2 GOAT XIs) · 2 groups of 28 · Super 20 · seeded QFs — stages advance ONLY via `cvt tbecs_next`
        }
        cond_map = {"manual": "manual", "auto": "auto", "home": "home", "home_pitch": "home", "homepitch": "home"}
        order_map = {"random": "random", "any": "random",
                     "schedule": "sequential", "strict": "sequential", "sequential": "sequential",
                     "round": "round", "rounds": "round"}
        t_type = "round_robin"
        for opt in options:
            try:
                key, value = opt.split('=', 1)
                if key == 'impact_player': kwargs['impact_player'] = to_bool(value)
                elif key == 'injuries': kwargs['injuries'] = to_bool(value)
                elif key == 'injury_tier':
                    it = value.strip().lower()
                    if it not in ('high', 'low'):
                        return await ctx.send(f"❌ Invalid injury_tier `{value}`. Use `high` (ACL-style, frequent) or `low` (normal, default).")
                    kwargs['injury_tier'] = it
                elif key in ('conditions', 'cond'):
                    cm = cond_map.get(value.strip().lower())
                    if not cm:
                        return await ctx.send(f"❌ Invalid conditions `{value}`. Use `manual`, `auto`, or `home`.")
                    kwargs['conditions'] = cm
                elif key in ('order', 'match_order'):
                    om = order_map.get(value.strip().lower())
                    if not om:
                        return await ctx.send(f"❌ Invalid order `{value}`. Use `random` (any match), `schedule` (strict order), or `round` (round by round).")
                    kwargs['match_order'] = om
                elif key in ('stadiums', 'stadium'):
                    sm = {"random": "random", "none": "random", "linked": "linked", "link": "linked", "home": "linked"}.get(value.strip().lower())
                    if not sm:
                        return await ctx.send(f"❌ Invalid stadiums `{value}`. Use `random` (default) or `linked` (home stadium with fixed pitch).")
                    kwargs['stadium_mode'] = sm
                elif key in ('event', 'event_type', 'type'):
                    et = event_map.get(value.strip().lower())
                    if not et:
                        return await ctx.send(f"❌ Invalid event `{value}`. Use `roundrobin`, `double_rr`, `t20wc`, `ccodi`, `ipl`, `acl`, or `custom`.")
                    t_type = et
            except ValueError:
                return await ctx.send(f"❌ Invalid option format: `{opt}`. Must be `key=value`.")

        if not ctx.author.guild_permissions.administrator and ctx.author.id not in OWNER_IDS:
            return await ctx.send("❌ Only Server Admins can initialize a tournament.")
        
        server_id = str(ctx.guild.id)
        _, _, _, s_tier, _ = get_tier_status(str(ctx.author.id), server_id)
        if s_tier not in ["Gold", "Diamond"]:
            return await ctx.send("❌ **Access Denied:** Only servers with **Gold** or **Diamond** tier can host tournaments.")

        if get_server_tournament(server_id):
            return await ctx.send("❌ A tournament already exists in this server!")
        
        format_map = {"t20": 20, "odi": 50, "test": 90}
        format_overs = format_map.get(format_str.lower())
        if not format_overs:
            return await ctx.send(f"❌ Invalid format '{format_str}'. Use one of: T20, ODI, Test.")

        # injury_tier only matters when injuries=true; unset -> low by default
        # for every event type, including ACL. High must be picked explicitly.
        injury_tier = kwargs['injury_tier'] or "low"

        t_data = {
            "server_id": server_id, "name": name, "managers": [str(ctx.author.id)], "teams": [],
            "status": "registration", "schedule": [], "current_match_idx": 0, "stats": {},
            "format_overs": format_overs, "min_squad": 11, "max_squad": 15,
            "impact_player": kwargs['impact_player'], "injuries_enabled": kwargs['injuries'],
            "injury_tier": injury_tier,
            "tournament_type": t_type,
            "conditions_mode": ("home" if kwargs['stadium_mode'] == "linked" else kwargs['conditions']),
            "match_order": kwargs['match_order'],
            "stadium_mode": kwargs['stadium_mode'],
            "stadiums": default_stadium_pool(t_type),
        }

        # TBECS: bot-owner only. Pre-seed the two GOAT XIs (they occupy 2 of the 56
        # slots) and widen squads to 20. Everything else follows normal registration.
        if t_type == "tbecs":
            if ctx.author.id not in OWNER_IDS:
                return await ctx.send("❌ TBECS events can only be created by the bot owner.")
            from league.tbecs_manager import TBECS_CONFIG, build_goat_teams
            t_data["min_squad"] = TBECS_CONFIG["min_squad"]
            t_data["max_squad"] = TBECS_CONFIG["max_squad"]
            t_data["teams"] = build_goat_teams(ADMIN_DISCORD_ID)
            # TBECS is always: any match anytime, home fixtures at the home team's
            # linked ground on its fixed pitch. Injuries default ON but an explicit
            # injuries=false is honoured; impact_player comes straight from the option.
            t_data["match_order"] = "random"
            t_data["stadium_mode"] = "linked"
            t_data["conditions_mode"] = "home"
            if not any(o.split("=", 1)[0].strip() == "injuries" for o in options if "=" in o):
                t_data["injuries_enabled"] = True
            save_tournament(t_data)
            return await ctx.send(
                f"🐐 **TBECS Created:** `{name}` — {TBECS_CONFIG['display_name']}\n"
                f"**{TBECS_CONFIG['addable_teams']} addable teams** + the 2 pre-seeded GOAT XIs "
                f"(**{', '.join(g['name'] for g in t_data['teams'])}** — all 99/99, fun only, can NEVER qualify).\n"
                f"📋 Two groups of {TBECS_CONFIG['group_size']} → top {TBECS_CONFIG['stage1_qualifiers']} each → "
                f"Super 20 → seeded QFs (1v8…) → SFs → Final. Matches play in **any order**.\n"
                f"🏟️ **Home stadiums with fixed home pitches** — owners: `cvt set_home_stadium \"<team>\" <ground> <pitch>`; "
                f"managers fill everyone left with `cvt tbecs_assign_homes`.\n"
                f"🎨 Teams without a submitted logo/colour get a default at start.\n"
                + (f"🚑 **Injuries: ON** ({'High' if t_data['injury_tier'] == 'high' else 'Low'} chance)\n" if t_data['injuries_enabled'] else "")
                +
                f"`cvt add_team \"<team>\" @owner [A/B]` ×{TBECS_CONFIG['addable_teams']} (group optional — the rest are balanced at start), "
                f"squads {TBECS_CONFIG['min_squad']}–{TBECS_CONFIG['max_squad']} players, then `cvt start`.\n"
                f"⏭️ Stages NEVER auto-advance: after each stage completes, the owner runs `cvt tbecs_next`."
            )

        # Custom: park in "configuring" and run the setup wizard - registration
        # only opens once the creator confirms their format.
        if t_type == "custom":
            t_data["status"] = "configuring"
            save_tournament(t_data)
            view = CustomSetupView(server_id, ctx.author.id, name)
            view.message = await ctx.send(embed=view._embed(), view=view)
            return

        save_tournament(t_data)
        type_label = {"double_round_robin": "Double Round Robin", "t20_world_cup": "T20 World Cup", "acl": "Akatsuki Cricket League", "ccodi": "CCODI", "rating": "Conquest League", "ipl": "Indian Premier League", "custom": "Custom Tournament"}.get(t_type, "Round Robin")
        extra = ""
        if t_type == "acl":
            extra = "\n🔴 **ACL needs exactly 14 teams** — each plays every other once (91 matches) → Top 6 Playoffs → Super Cup."
            extra += f"\n🏟️ **Stadiums:** {len(DEFAULT_ACL_STADIUMS)} venues pre-loaded — fixtures get a random one at start. Edit with `cvt stadium_add`/`cvt stadiums` before `cvt start`."
        elif t_type == "t20_world_cup":
            extra = "\n⚠️ **T20 World Cup needs exactly 16 teams** in 4 groups of 4."
        elif t_type == "ccodi":
            extra = ("\n🏏 **CCODI needs exactly 10 teams** in 2 groups of 5 (`cvt add_team \"<team>\" @owner A/B`).\n"
                     "🗓️ Round-wise double round robin (10 rounds × 4 matches, one game per team per round) — "
                     "**5 stadiums** pre-loaded, no venue repeats within a round "
                     "(edit with `cvt stadium_add`/`cvt stadiums`).\n"
                     "🏆 Top 2 per group → KO1 (A1vB1) & KO2 (A2vB2) → Qualifier 1 / Eliminator → Qualifier 2 → Final.")
        elif t_type == "ipl":
            extra = ("\n🏆 **IPL needs exactly 10 teams** — no groups (`cvt add_team \"<team>\" @owner`).\n"
                     "📋 **Add order = seeding** — the draw pairs seeds 1&2, 3&4, … and each pair plays **twice** (the CSK-v-MI slot). Add your strongest sides first.\n"
                     "🗓️ **70 league matches, 14 per team** (5 opponents twice, 4 once) over **14 rounds of 5** — one game per team per round, 7 home & 7 away.\n"
                     "🏅 One combined table → Top 4: Qualifier 1 (1v2) · Eliminator (3v4) → Qualifier 2 → Final.")
        elif t_type == "double_round_robin":
            extra = "\n🔁 **Double Round Robin:** every team plays every other team twice, once each way."
        if kwargs['stadium_mode'] == "linked":
            extra += ("\n🏟️ **Stadiums: Linked** — every team sets a home ground with a FIXED pitch: "
                      "`cvt set_home_stadium \"<team>\" <stadium name> <pitch>`. Home fixtures are played there, "
                      "on that pitch. Can't start until all teams have one (`cvt home_stadiums` to check).")
        elif kwargs['conditions'] == "auto":
            extra += "\n🎲 **Conditions: Auto** — pitch & weather auto-assigned per match."
        elif kwargs['conditions'] == "home":
            extra += "\n🏟️ **Conditions: Home Pitch** — set each team's home pitch with `cvt set_home_pitch \"<team>\" <pitch>`. Can't start until **all** teams have one (`cvt homepitch` to check)."
        if kwargs['match_order'] != "random":
            extra += f"\n{MATCH_ORDER_LABELS[kwargs['match_order']]}"
        if kwargs['injuries']:
            extra += f"\n🚑 **Injuries: ON** ({'High' if injury_tier == 'high' else 'Low'} chance)"
        await ctx.send(f"🏆 **Tournament Created:** `{name}`  ·  {type_label}\nUse `cv tournament add_team` to get started!{extra}")

    @tournament.command(name="add_team", help="[MANAGER] Add a team and assign an Owner.\nUsage: tournament add_team \"<team_name>\" <@owner> [group]\nGroup (A/B/C/D) required for T20 World Cup & CCODI. Order doesn't matter — the @owner and group are found anywhere in the line.")
    async def t_add_team(self, ctx, *, args: str = ""):
        server_id = str(ctx.guild.id)
        tourney = get_server_tournament(server_id)
        if not tourney: return await ctx.send("❌ No tournament exists.")

        is_mgr = (ctx.author.id in OWNER_IDS) or (ctx.author.guild_permissions.administrator) or (str(ctx.author.id) in tourney.get("managers", []))
        if not is_mgr: return await ctx.send("❌ Managers only.")
        if tourney["status"] != "registration": return await ctx.send("❌ Cannot add teams after tournament has started.")

        # Flexible parsing: the @owner mention and the group letter are found ANYWHERE in
        # the line (quoted or unquoted team names, any argument order, `group=A` too).
        if not ctx.message.mentions:
            return await ctx.send("❌ Ping the team's owner — `cvt add_team \"<team>\" @owner [group]`.")
        owner = ctx.message.mentions[0]
        txt = re.sub(r"<@!?\d+>", "", args).strip()

        t_type = tourney.get("tournament_type", "round_robin")
        group_val = None
        if t_type in ("t20_world_cup", "ccodi"):
            valid_groups = ["A", "B"] if t_type == "ccodi" else ["A", "B", "C", "D"]
            cap = 5 if t_type == "ccodi" else 4
            gm = (re.search(r"(?:^|\s)group\s*[=:]?\s*([a-dA-D])(?=\s|$)", txt)
                  or re.search(r"(?:^|\s)([a-dA-D])\s*$", txt)
                  or re.search(r"^\s*([a-dA-D])(?=\s)", txt))
            if not gm:
                return await ctx.send(f"❌ **Group ({'/'.join(valid_groups)}) is required** — `cvt add_team \"<team>\" @owner <group>`.")
            group_val = gm.group(1).upper()
            txt = (txt[:gm.start()] + " " + txt[gm.end():]).strip()
            if group_val not in valid_groups:
                return await ctx.send(f"❌ Group must be **{', '.join(valid_groups)}**.")
            if sum(1 for t in tourney["teams"] if t.get("group") == group_val) >= cap:
                return await ctx.send(f"❌ Group **{group_val}** already has {cap} teams.")
        elif t_type == "ipl" and len(tourney["teams"]) >= 10:
            return await ctx.send("❌ **IPL is full** — 10 teams already added.")
        elif t_type == "tbecs":
            # Group is OPTIONAL here (A/B); unassigned teams get balanced at start.
            # Cap: 27 addable per group — the 28th slot in each is its GOAT XI.
            from league.tbecs_manager import TBECS_CONFIG as _TBC
            if sum(1 for t in tourney["teams"] if not t.get("goat")) >= _TBC["addable_teams"]:
                return await ctx.send(f"❌ **TBECS is full** — all {_TBC['addable_teams']} addable slots taken (the other 2 are the GOAT XIs).")
            gm = (re.search(r"(?:^|\s)group\s*[=:]?\s*([abAB])(?=\s|$)", txt)
                  or re.search(r"(?:^|\s)([abAB])\s*$", txt))
            if gm:
                group_val = gm.group(1).upper()
                txt = (txt[:gm.start()] + " " + txt[gm.end():]).strip()
                cap = _TBC["group_size"] - 1
                if sum(1 for t in tourney["teams"] if t.get("group") == group_val and not t.get("goat")) >= cap:
                    return await ctx.send(f"❌ Group **{group_val}** already has {cap} addable teams.")
        elif t_type == "custom":
            cfg = tourney.get("custom_config") or {}
            st0 = (cfg.get("stages") or [{}])[0]
            want = st0.get("groups", 0) * st0.get("teams_per_group", 0)
            if want and len(tourney["teams"]) >= want:
                return await ctx.send(f"❌ **Tournament is full** — this custom format takes exactly {want} teams.")
            if st0.get("assignment") == "manual" and st0.get("groups", 1) > 1:
                letters = custom_stage_letters(st0)
                lset = "".join(letters)
                gm = (re.search(rf"(?:^|\s)group\s*[=:]?\s*([{lset}{lset.lower()}])(?=\s|$)", txt)
                      or re.search(rf"(?:^|\s)([{lset}{lset.lower()}])\s*$", txt)
                      or re.search(rf"^\s*([{lset}{lset.lower()}])(?=\s)", txt))
                if not gm:
                    return await ctx.send(f"❌ **Group ({'/'.join(letters)}) is required** — `cvt add_team \"<team>\" @owner <group>`.")
                group_val = gm.group(1).upper()
                txt = (txt[:gm.start()] + " " + txt[gm.end():]).strip()
                if sum(1 for t in tourney["teams"] if t.get("group") == group_val) >= st0["teams_per_group"]:
                    return await ctx.send(f"❌ Group **{group_val}** already has {st0['teams_per_group']} teams.")

        team_name = txt.strip().strip('"').strip("'").strip()[:30]
        if not team_name:
            return await ctx.send("❌ Missing the team name — `cvt add_team \"<team>\" @owner [group]`.")

        if any(t["name"].lower() == team_name.lower() for t in tourney["teams"]):
            return await ctx.send("❌ Team name already exists.")
        # GOAT XIs don't count against their caretaker's one-team-per-owner limit.
        if any(t["owner_id"] == str(owner.id) for t in tourney["teams"] if not t.get("goat")):
            return await ctx.send(f"❌ {owner.mention} already owns a team.")

        tourney["teams"].append({"name": team_name, "owner_id": str(owner.id), "squad": [], "group": group_val})
        save_tournament(tourney)
        grp_txt = f" · Group **{group_val}**" if group_val else ""
        if t_type == "ipl":
            # Add order = seed order, which is what pairs teams up in the fixture draw.
            n = len(tourney["teams"])
            grp_txt = f" · Seed **{n}**" + (f" · {10 - n} to go" if n < 10 else " · **squad complete**")
        await ctx.send(f"✅ Team **{team_name}**{grp_txt} added! Owner: {owner.mention}")

    @tournament.command(name="replace_player", help="[MANAGER] Replace a player in a team's squad.\nUsage: tournament replace_player \"<team>\" \"<out_player>\" \"<in_player>\"")
    async def t_replace_player(self, ctx, team_name: str, out_player: str, in_player: str):
        server_id = str(ctx.guild.id)
        tourney = get_server_tournament(server_id)
        
        is_mgr = (ctx.author.id in OWNER_IDS) or (ctx.author.guild_permissions.administrator) or (tourney and str(ctx.author.id) in tourney.get("managers", []))
        if not tourney: return await ctx.send("❌ No tournament exists.")
        if not is_mgr: return await ctx.send("❌ Managers only.")
        
        team = self._team_by_ref(ctx, tourney, team_name)
        if not team: return await ctx.send(f"❌ Team '{team_name}' not found (use the team name or ping its @owner).")
        if not team.get("squad"): return await ctx.send(f"❌ Team '{team['name']}' has no squad submitted yet.")
            
        old_p = next((p for p in team["squad"] if p["name"].lower() == out_player.lower()), None)
        if not old_p:
            close = difflib.get_close_matches(out_player, [p["name"] for p in team["squad"]], n=1, cutoff=0.5)
            if close: old_p = next(p for p in team["squad"] if p["name"] == close[0])
            else: return await ctx.send(f"❌ Player '{out_player}' not found in team '{team_name}'.")
            
        db_players = get_all_players()
        new_p = next((p for p in db_players if p["name"].lower() == in_player.lower()), None)
        if not new_p:
            close = difflib.get_close_matches(in_player, [p["name"] for p in db_players], n=1, cutoff=0.6)
            if close: new_p = next(p for p in db_players if p["name"] == close[0])
            else: return await ctx.send(f"❌ Player '{in_player}' not found in the global database.")
            
        if any(p["name"] == new_p["name"] for p in team["squad"]):
            return await ctx.send(f"❌ '{new_p['name']}' is already in the squad.")
            
        idx = team["squad"].index(old_p)
        team["squad"][idx] = new_p
        
        save_tournament(tourney)
        await ctx.send(f"✅ **Squad Updated for {team['name']}:**\n🔴 OUT: {old_p['name']}\n🟢 IN: {new_p['name']}")

    @tournament.command(name="submit_squad", aliases=["ss"], help="[OWNER/MANAGER] Submit a tournament squad (15 players).\nUsage: tournament submit_squad [team_name]")
    async def t_submit_squad(self, ctx, *, team_name: str = None):
        server_id = str(ctx.guild.id)
        tourney = get_server_tournament(server_id)
        
        if not tourney: return await ctx.send("❌ No tournament exists.")
        if tourney["status"] != "registration": return await ctx.send("❌ Registration is closed.")
        
        is_mgr = (ctx.author.id in OWNER_IDS) or (ctx.author.guild_permissions.administrator) or (str(ctx.author.id) in tourney.get("managers", []))
        
        if team_name:
            if not is_mgr:
                return await ctx.send("❌ Only Managers can submit for another team.")
            team = self._team_by_ref(ctx, tourney, team_name)
            if not team: return await ctx.send(f"❌ Team '{team_name}' not found (use the team name or ping its @owner).")
        else:
            team = next((t for t in tourney["teams"] if t["owner_id"] == str(ctx.author.id)), None)
            if not team: return await ctx.send("❌ You do not own a team. Managers must provide the `team_name` parameter.")
        
        min_s = tourney.get("min_squad", 11)
        max_s = tourney.get("max_squad", 15)
        await ctx.send(f"📋 Please reply to this message with the **{min_s} to {max_s} Player Squad** for **{team['name']}** (One player name per line). You have 3 minutes.")
        
        def check(m):
            return m.author.id == ctx.author.id and m.channel.id == ctx.channel.id
            
        try:
            msg = await self.bot.wait_for('message', timeout=180.0, check=check)
        except asyncio.TimeoutError:
            return await ctx.send("⏳ Time expired. Please run `cv tournament submit_squad` again.")
            
        db_players = get_all_players()
        db_map = {p["name"].lower(): p for p in db_players}
        db_names_list = list(db_map.keys())
        
        found_players = []
        missing = []
        fuzzy_corrections = []
        seen = set()

        lines = [l.strip() for l in msg.content.split("\n") if l.strip()]
        for line in lines[:(max_s + 3)]:
            q = line.lower()
            match = db_map.get(q)
            if not match:
                fuzz = difflib.get_close_matches(q, db_names_list, n=1, cutoff=0.6)
                if fuzz: match = db_map[fuzz[0]]

            if match:
                if match["name"] not in seen and len(found_players) < max_s:
                    found_players.append(match)
                    seen.add(match["name"])
                    if match["name"].lower() != q:
                        fuzzy_corrections.append((line, match["name"]))
            else:
                missing.append(line)

        if missing or len(found_players) < min_s:
            err = f"❌ **Roster Invalid ({len(found_players)}/{min_s} Minimum Found)**\n"
            if missing: err += f"Missing: {', '.join(missing)}\n"
            err += "Please fix the names and try again."
            return await ctx.send(err)

        view = SquadConfirmView(ctx.author.id)
        confirm_msg = await ctx.send(embed=build_squad_confirm_embed(team["name"], found_players, fuzzy_corrections), view=view)
        await view.wait()
        if view.value is None:
            return await confirm_msg.edit(content="⏳ Confirmation timed out — squad **not** saved. Run `cv tournament submit_squad` again.", embed=None, view=None)
        if view.value is False:
            return await confirm_msg.edit(content="❌ Squad submission cancelled. Run `cv tournament submit_squad` again to retry.", embed=None, view=None)

        team["squad"] = found_players
        save_tournament(tourney)
        await confirm_msg.edit(content=f"✅ **Squad Confirmed and Saved for {team['name']}!**\nRegistered {len(found_players)} players.", embed=None, view=None)

    @tournament.command(name="add_player", aliases=["addp", "ap"], help="[OWNER/MANAGER] Add player(s) to a squad before the tournament starts.\nUsage: tournament add_player [@owner] <player1>, <player2>, ...\n(Owners edit their own team; managers can target another team by pinging its @owner.)")
    async def t_add_player(self, ctx, *, args: str = ""):
        server_id = str(ctx.guild.id)
        tourney = get_server_tournament(server_id)
        if not tourney: return await ctx.send("❌ No tournament exists.")
        if tourney.get("status") != "registration":
            return await ctx.send("❌ Squads are locked — players can only be added before the tournament starts.")

        team, args, err = self._resolve_squad_target(ctx, tourney, args)
        if err: return await ctx.send(err)

        names = [n.strip() for n in args.split(",") if n.strip()]
        if not names:
            return await ctx.send("❌ Usage: `cv tournament add_player <player1>, <player2>, ...`")

        squad = team.get("squad") or []
        max_s = tourney.get("max_squad", 15)
        db_players = get_all_players()
        db_names = [p["name"] for p in db_players]

        added, already, notfound, full = [], [], [], []
        for nm in names:
            if len(squad) >= max_s:
                full.append(nm); continue
            p = next((x for x in db_players if x["name"].lower() == nm.lower()), None)
            if not p:
                close = difflib.get_close_matches(nm, db_names, n=1, cutoff=0.6)
                if close: p = next(x for x in db_players if x["name"] == close[0])
            if not p:
                notfound.append(nm); continue
            if any(x["name"] == p["name"] for x in squad):
                already.append(p["name"]); continue
            squad.append(p); added.append(p["name"])

        team["squad"] = squad
        save_tournament(tourney)

        lines = [f"📋 **{team['name']}** — {len(squad)}/{max_s} players"]
        if added: lines.append(f"🟢 Added: {', '.join(added)}")
        if already: lines.append(f"⚪ Already in squad: {', '.join(already)}")
        if notfound: lines.append(f"🔴 Not found in DB: {', '.join(notfound)}")
        if full: lines.append(f"🚫 Squad full ({max_s}) — skipped: {', '.join(full)}")
        await ctx.send("\n".join(lines))

    @tournament.command(name="remove_player", aliases=["removep", "rmp", "delp"], help="[OWNER/MANAGER] Remove player(s) from a squad before the tournament starts.\nUsage: tournament remove_player [@owner] <player1>, <player2>, ...\n(Owners edit their own team; managers can target another team by pinging its @owner.)")
    async def t_remove_player(self, ctx, *, args: str = ""):
        server_id = str(ctx.guild.id)
        tourney = get_server_tournament(server_id)
        if not tourney: return await ctx.send("❌ No tournament exists.")
        if tourney.get("status") != "registration":
            return await ctx.send("❌ Squads are locked — players can only be removed before the tournament starts.")

        team, args, err = self._resolve_squad_target(ctx, tourney, args)
        if err: return await ctx.send(err)
        squad = team.get("squad") or []
        if not squad:
            return await ctx.send(f"❌ **{team['name']}**'s squad is empty — nothing to remove.")

        names = [n.strip() for n in args.split(",") if n.strip()]
        if not names:
            return await ctx.send("❌ Usage: `cv tournament remove_player <player1>, <player2>, ...`")

        removed, notfound = [], []
        for nm in names:
            p = next((x for x in squad if x["name"].lower() == nm.lower()), None)
            if not p:
                close = difflib.get_close_matches(nm, [x["name"] for x in squad], n=1, cutoff=0.5)
                if close: p = next(x for x in squad if x["name"] == close[0])
            if not p:
                notfound.append(nm); continue
            squad.remove(p); removed.append(p["name"])

        team["squad"] = squad
        save_tournament(tourney)

        min_s = tourney.get("min_squad", 11)
        lines = [f"📋 **{team['name']}** — {len(squad)} players"]
        if removed: lines.append(f"🔴 Removed: {', '.join(removed)}")
        if notfound: lines.append(f"⚪ Not in squad: {', '.join(notfound)}")
        if len(squad) < min_s:
            lines.append(f"⚠️ Below minimum ({len(squad)}/{min_s}) — add more before `cv tournament start`.")
        await ctx.send("\n".join(lines))

    @tournament.command(name="squad", help="View a team's tournament squad and player ratings.\nUsage: tournament squad [team_name | @owner]")
    async def t_squad(self, ctx, *, team_name: str = None):
        server_id = str(ctx.guild.id)
        tourney = get_server_tournament(server_id)
        if not tourney: return await ctx.send("❌ No tournament exists.")

        if ctx.message.mentions:
            owner = ctx.message.mentions[0]
            team = next((t for t in tourney["teams"] if t["owner_id"] == str(owner.id)), None)
            if not team: return await ctx.send(f"❌ {owner.mention} does not own a team in this tournament.")
        elif team_name:
            team = next((t for t in tourney["teams"] if t["name"].lower() == team_name.lower()), None)
            if not team: return await ctx.send(f"❌ Team '{team_name}' not found.")
        else:
            team = next((t for t in tourney["teams"] if t["owner_id"] == str(ctx.author.id)), None)
            if not team: return await ctx.send("❌ You do not own a team. Specify a `team_name` or `@owner`.")
            
        if not team.get("squad"):
            return await ctx.send(f"❌ **{team['name']}** has not submitted their squad yet.")
            
        batters, wks, all_rounders, bowlers = [], [], [], []
        for p in team["squad"]:
            role = p["role"]
            if "WK" in role: wks.append(p)
            elif "All-Rounder" in role: all_rounders.append(p)
            elif "Bowler" in role: bowlers.append(p)
            else: batters.append(p)
            
        batters.sort(key=lambda x: x["bat"], reverse=True)
        wks.sort(key=lambda x: x["bat"], reverse=True)
        all_rounders.sort(key=lambda x: (x["bat"] + x["bowl"]), reverse=True)
        bowlers.sort(key=lambda x: x["bowl"], reverse=True)
        
        embed = discord.Embed(title=f"📋 Squad: {team['name']}", description=f"👤 **Owner:** <@{team['owner_id']}> | **Total Players:** {len(team['squad'])}", color=discord.Color.blue())
        
        def format_player(p, cat):
            arch = p["archetype"]
            style = p["role"].split("_", 1)[1].replace("_", " ") if "_" in p["role"] else ""
            if p.get("injured"):
                sev = p.get("injury_matches_left", p.get("injury_severity", 1))
                inj = f" 🚑 *(misses next {sev} team match{'es' if sev > 1 else ''})*"
            else:
                inj = ""
            if cat == "bat":  return f"**{p['name']}** *(Batter)*{inj}"
            elif cat == "wk": return f"**{p['name']}** *(WK Batter)*{inj}"
            elif cat == "ar": return f"**{p['name']}** *({style} All-Rounder)*{inj}" if style else f"**{p['name']}** *(All-Rounder)*{inj}"
            else:             return f"**{p['name']}** *({style} Bowler)*{inj}" if style else f"**{p['name']}** *(Bowler)*{inj}"

        if batters: embed.add_field(name="🏏 Batters", value="\n".join([format_player(p, "bat") for p in batters]), inline=False)
        if wks: embed.add_field(name="🧤 Wicket-Keepers", value="\n".join([format_player(p, "wk") for p in wks]), inline=False)
        if all_rounders: embed.add_field(name="⚔️ All-Rounders", value="\n".join([format_player(p, "ar") for p in all_rounders]), inline=False)
        if bowlers: embed.add_field(name="🎯 Bowlers", value="\n".join([format_player(p, "bowl") for p in bowlers]), inline=False)

        if tourney.get("tournament_type") == "t20_world_cup":
            embed.set_image(url="attachment://t20_banner.png")
            await ctx.send(embed=embed, file=discord.File("assets/t20_banner.png"))
        else:
            await ctx.send(embed=embed)

    @tournament.command(name="start", help="[MANAGER] Lock registration and generate schedule.\nUsage: tournament start")
    async def t_start(self, ctx, league: str = None):
        server_id = str(ctx.guild.id)
        tourney = get_server_tournament(server_id)

        # `cvt start rating` / `cvt start conquest` -> create the Conquest (rating) League.
        if league and league.strip().lower() in ("rating", "conquest", "cql", RATING_CONFIG["display_name"].lower()):
            if not tourney:
                if not ctx.author.guild_permissions.administrator and ctx.author.id not in OWNER_IDS:
                    return await ctx.send("❌ Only Server Admins can start a Conquest League.")
                tourney = create_rating_tournament(server_id, ctx.author.id)
                save_tournament(tourney)
                return await ctx.send(
                    f"🟣 **{tourney['name']} ({RATING_CONFIG['short_name']}) — REGISTRATION OPEN!**\n"
                    f"An **open rating ladder** — challenge anyone, anytime; **skill climbs the ranks, not grinding**. "
                    f"No elimination; play ≥{RATING_CONFIG['min_games_qualify']} games to make the Top-{RATING_CONFIG['playoff_teams']} playoffs.\n\n"
                    f"**Next steps:**\n"
                    f"1️⃣ `cvt add_team \"<name>\" <@owner>` for each team\n"
                    f"2️⃣ owners `cvt ss` to submit squads (loaded from your auction)\n"
                    f"3️⃣ `cvt start` → the ladder goes live\n"
                    f"4️⃣ owners `cvt challenge \"<team>\"` to play · `cvt ratings` for the ladder\n"
                    f"⚔️ Trades (`cvt trade`) & performance boosts (`cvt boost`) are live all season."
                )
            elif not is_rating_tournament(tourney):
                return await ctx.send("❌ A different tournament already exists in this server. Finish or `cvt force_delete` it first.")

        is_mgr = (ctx.author.id in OWNER_IDS) or (ctx.author.guild_permissions.administrator) or (tourney and str(ctx.author.id) in tourney.get("managers", []))
        if not tourney: return await ctx.send("❌ No tournament exists.")
        if not is_mgr: return await ctx.send("❌ Managers only.")
        if tourney["status"] == "configuring":
            return await ctx.send("❌ The custom-format setup wizard wasn't finished — complete it (or `cvt force_delete` and recreate).")
        if tourney["status"] != "registration": return await ctx.send("❌ Tournament already started.")

        # Validate startability (team counts, squads, and home pitches if home mode).
        err = self._validate_startable(tourney)
        if err:
            return await ctx.send(err)

        # Conditions mode was chosen at create - generate straight away.
        await self._generate_and_start(ctx.channel, tourney)

    @tournament.command(name="status", aliases=["sched"], help="View the current tournament schedule and standings.\nUsage: tournament status")
    async def t_status(self, ctx):
        server_id = str(ctx.guild.id)
        tourney = get_server_tournament(server_id)
        if not tourney:
            return await ctx.send("❌ No tournament exists in this server.")

        # TBECS: 953 matches would mean hundreds of fixture pages - status is ONE
        # dashboard embed instead (progress, leaders, latest results, knockouts).
        if tourney.get("tournament_type") == "tbecs":
            from league.tbecs_manager import build_tbecs_status_embed
            return await ctx.send(embed=build_tbecs_status_embed(tourney))

        if tourney["status"] == "registration":
            t_type = tourney.get("tournament_type", "round_robin")
            type_label = {"double_round_robin": "Double Round Robin", "t20_world_cup": "T20 World Cup", "acl": "Akatsuki Cricket League", "ccodi": "CCODI", "rating": "Conquest League", "ipl": "Indian Premier League", "custom": "Custom Tournament"}.get(t_type, "Round Robin")
            embed = discord.Embed(title=f"🏆 {tourney['name']}", color=discord.Color.gold())
            cmode = tourney.get("conditions_mode", "manual")
            cmode_txt = {"auto": "🎲 Auto conditions", "home": "🏟️ Home-Pitch conditions"}.get(cmode, "🎛️ Manual conditions")
            embed.description = f"📝 **Registration Phase** · {type_label} · {cmode_txt}"
            is_home = (cmode == "home")
            team_lines = []
            for t in tourney["teams"]:
                grp = f" · Group **{t['group']}**" if t.get("group") else ""
                hp = ""
                if is_home:
                    cp = canonical_pitch(t.get("home_pitch"))
                    hp = f" · 🏟️ **{cp}**" if cp else " · 🏟️ ❌ *no home pitch*"
                team_lines.append(f"• **{t['name']}**{grp} (<@{t['owner_id']}>) — {len(t.get('squad', []))}/{tourney.get('max_squad', 15)} players{hp}")
            if is_home:
                set_n = sum(1 for t in tourney["teams"] if canonical_pitch(t.get("home_pitch")))
                embed.add_field(name="🏟️ Home Pitches", value=f"**{set_n}/{len(tourney['teams'])}** teams set — all required before `cvt start`. Use `cvt set_home_pitch \"<team>\" <pitch>`.", inline=False)
            if not team_lines:
                embed.add_field(name="Registered Teams", value="No teams yet.", inline=False)
            else:
                chunks, cur, cur_len = [], [], 0
                for line in team_lines:
                    if cur_len + len(line) + 1 > 1020 and cur:
                        chunks.append("\n".join(cur)); cur, cur_len = [], 0
                    cur.append(line); cur_len += len(line) + 1
                if cur: chunks.append("\n".join(cur))
                for i, chunk in enumerate(chunks):
                    embed.add_field(name="Registered Teams" if i == 0 else "​", value=chunk, inline=False)
            embed.set_footer(text=f"Format: {tourney.get('format_overs', 20)} overs · Squad: {tourney.get('min_squad', 11)}–{tourney.get('max_squad', 15)} players")
            if t_type == "t20_world_cup":
                embed.set_image(url="attachment://t20_banner.png")
                return await ctx.send(embed=embed, file=discord.File("assets/t20_banner.png"))
            return await ctx.send(embed=embed)

        t_type = tourney.get("tournament_type", "round_robin")
        _ccodi_roundwise = (t_type == "ccodi" and
                            any(isinstance(m.get("round"), int) for m in tourney.get("schedule", [])))
        if _ccodi_roundwise:
            # New CCODI seasons: one page per round (4 matches, distinct venues) + knockouts.
            pages = _build_ccodi_round_pages(tourney)
            hint = "Round-wise fixtures — every team plays once per round. `cvt groups` for group views."
        elif t_type in ("t20_world_cup", "ccodi"):
            pages = _build_flat_pages(tourney)
            hint = "Use `cvt groups` to view fixtures by group."
        else:
            pages = _build_status_pages(tourney)
            hint = ("14 rounds — every team plays once per round, 14 matches each."
                    if t_type == "ipl" else None)

        if not pages:
            return await ctx.send("❌ No schedule generated yet. Run `cv tournament start` first.")

        view = TournamentStatusView(tourney, pages)
        embed = _build_status_embed(tourney, pages[view.idx])

        if tourney["status"] == "completed":
            final = next((m for m in tourney.get("schedule", []) if m.get("round") == "Final"), None)
            winner = final["result"]["winner"] if final and final.get("result") else "TBD"
            embed.description = f"👑 **Champions: {winner}**"
        elif hint:
            embed.set_footer(text=hint)

        if t_type == "t20_world_cup":
            embed.set_image(url="attachment://t20_banner.png")
            await ctx.send(embed=embed, view=view, file=discord.File("assets/t20_banner.png"))
        else:
            await ctx.send(embed=embed, view=view)

        if t_type == "t20_world_cup":
            ko_buf = await run_render(generate_t20wc_knockouts_image, tourney)
            if ko_buf:
                await ctx.send(file=discord.File(ko_buf, filename="knockouts.png"))

    @tournament.command(name="groups", help="[T20 WC] View schedule grouped by stage/group.\nUsage: tournament groups")
    async def t_groups(self, ctx):
        server_id = str(ctx.guild.id)
        tourney = get_server_tournament(server_id)
        if not tourney:
            return await ctx.send("❌ No tournament exists in this server.")
        if tourney.get("tournament_type") not in ("t20_world_cup", "ccodi"):
            return await ctx.send("❌ This command is only available for group-based tournaments (T20 World Cup / CCODI).")
        if tourney["status"] == "registration":
            return await ctx.send("❌ Tournament hasn't started yet. Use `cv tournament status` to see registration info.")

        pages = _build_status_pages(tourney)
        if not pages:
            return await ctx.send("❌ No schedule generated yet. Run `cv tournament start` first.")

        view = TournamentStatusView(tourney, pages)
        embed = _build_status_embed(tourney, pages[view.idx])

        if tourney["status"] == "completed":
            final = next((m for m in tourney.get("schedule", []) if m.get("round") == "Final"), None)
            winner = final["result"]["winner"] if final and final.get("result") else "TBD"
            embed.description = f"👑 **Champions: {winner}**"

        embed.set_image(url="attachment://t20_banner.png")
        await ctx.send(embed=embed, view=view, file=discord.File("assets/t20_banner.png"))

    @tournament.command(name="set_schedule", help="[OWNER] Set a custom fixture order for the tournament.\nUsage: tournament set_schedule")
    async def t_set_schedule(self, ctx):
        if ctx.author.id not in OWNER_IDS:
            return await ctx.send("❌ Owner only.")
        server_id = str(ctx.guild.id)
        tourney = get_server_tournament(server_id)
        if not tourney:
            return await ctx.send("❌ No tournament found.")
        if tourney["status"] == "registration":
            return await ctx.send("❌ Generate the schedule first (`cv tournament start`).")
        schedule = tourney.get("schedule", [])
        if not schedule:
            return await ctx.send("❌ No schedule exists yet.")

        # Show current fixture list for reference
        ref_lines = []
        for m in sorted(schedule, key=lambda x: x["match_id"]):
            ms, mg = m.get("stage", ""), m.get("group", "")
            if ms == "group" and mg:       tag = f"[G{mg}]"
            elif ms == "super8" and mg:    tag = f"[S8{mg}]"
            else:                          tag = "[KO]"
            icon = "✅" if m["status"] == "completed" else "⏳"
            ref_lines.append(f"`#{m['match_id']}` {tag} {m['team1']} vs {m['team2']} {icon}")

        # Send in chunks of 20 to avoid 2000-char limit
        for i in range(0, len(ref_lines), 20):
            await ctx.send("\n".join(ref_lines[i:i + 20]))

        await ctx.send(
            "📋 **Reply with the desired fixture order** — one match per line:\n"
            "`Team1 vs Team2`\n"
            "Matches not listed will be appended at the end in their current order. You have **5 minutes**."
        )

        def check(m):
            return m.author.id == ctx.author.id and m.channel.id == ctx.channel.id

        try:
            msg = await self.bot.wait_for("message", timeout=300.0, check=check)
        except asyncio.TimeoutError:
            return await ctx.send("⏳ Timed out. Schedule unchanged.")

        import re as _re
        lines = [l.strip() for l in msg.content.split("\n") if l.strip()]

        # Build lookup: frozenset of lowercased names -> match entry
        schedule_map = {}
        for m in schedule:
            schedule_map[frozenset([m["team1"].lower(), m["team2"].lower()])] = m

        all_team_names = list({name.lower() for m in schedule for name in [m["team1"], m["team2"]]})

        ordered, used_ids, errors = [], set(), []
        for line in lines:
            parts = _re.split(r'\s+vs\s+', line, maxsplit=1, flags=_re.IGNORECASE)
            if len(parts) != 2:
                errors.append(f"⚠️ Couldn't parse: `{line}`")
                continue
            t1_raw, t2_raw = parts[0].strip().lower(), parts[1].strip().lower()
            key = frozenset([t1_raw, t2_raw])
            match = schedule_map.get(key)
            if not match:
                t1c = difflib.get_close_matches(t1_raw, all_team_names, n=1, cutoff=0.6)
                t2c = difflib.get_close_matches(t2_raw, all_team_names, n=1, cutoff=0.6)
                if t1c and t2c:
                    match = schedule_map.get(frozenset([t1c[0], t2c[0]]))
            if not match:
                errors.append(f"❌ Not found: `{line}`")
                continue
            mid = match["match_id"]
            if mid in used_ids:
                errors.append(f"⚠️ Duplicate (skipped): `{line}`")
                continue
            ordered.append(match)
            used_ids.add(mid)

        if errors:
            await ctx.send("\n".join(errors[:10]) + (f"\n_…{len(errors) - 10} more errors_" if len(errors) > 10 else ""))

        if not ordered:
            return await ctx.send("❌ No valid matches found. Schedule unchanged.")

        # Append unspecified matches in their current order
        remainder = [m for m in sorted(schedule, key=lambda x: x["match_id"]) if m["match_id"] not in used_ids]
        new_schedule = ordered + remainder

        # Reassign match_ids so array index == match_id - 1 (invariant required by match engine)
        for i, m in enumerate(new_schedule):
            m["match_id"] = i + 1

        tourney["schedule"] = new_schedule
        save_tournament(tourney)

        conf = []
        for m in new_schedule[:15]:
            ms, mg = m.get("stage", ""), m.get("group", "")
            if ms == "group" and mg:    tag = f"[G{mg}]"
            elif ms == "super8" and mg: tag = f"[S8{mg}]"
            else:                       tag = "[KO]"
            icon = "✅" if m["status"] == "completed" else "⏳"
            conf.append(f"`#{m['match_id']}` {tag} {m['team1']} vs {m['team2']} {icon}")
        if len(new_schedule) > 15:
            conf.append(f"_…and {len(new_schedule) - 15} more_")
        await ctx.send(f"✅ **Schedule updated!** ({len(ordered)} reordered · {len(remainder)} appended)\n" + "\n".join(conf))

    @tournament.command(name="play_next", aliases=["pn"], help="[MANAGER] Launch the next pending tournament match.\nUsage: tournament play_next")
    async def t_play_next(self, ctx):
        server_id = str(ctx.guild.id)
        tourney = get_server_tournament(server_id)
        
        is_mgr = (ctx.author.id in OWNER_IDS) or (ctx.author.guild_permissions.administrator) or (tourney and str(ctx.author.id) in tourney.get("managers", []))
        if not tourney: return await ctx.send("❌ No tournament exists.")
        if not is_mgr: return await ctx.send("❌ Managers only.")
        if tourney["status"] != "active": return await ctx.send("❌ Tournament is not active.")
        
        schedule = tourney.get("schedule", [])
        current_round = next((m["round"] for m in schedule if m["status"] == "pending"), None)
        
        pending = next((m for m in schedule if m["status"] == "pending" and m["round"] == current_round), None)
        if not pending:
            return await ctx.send("🏆 All matches have been completed!")
        ok, gate_msg = match_order_gate(tourney, pending)
        if not ok:
            return await ctx.send(gate_msg)
        busy = _channel_busy_msg(ctx.channel.id)
        if busy:
            return await ctx.send(busy)

        r_label = f"Round {current_round}" if isinstance(current_round, int) else current_round
        await ctx.send(f"🚀 **Launching {r_label} — Match {pending['match_id']}...**")
        self.bot.dispatch("start_tournament_match", ctx.channel, ctx.author.id, tourney, pending)

    @tournament.command(name="play", help="[MANAGER/OWNER] Launch a match by ID. Owners can launch any of their own matches.\nUsage: tournament play <match_id>")
    async def t_play_match(self, ctx, match_id: int):
        server_id = str(ctx.guild.id)
        tourney = get_server_tournament(server_id)
        if not tourney: return await ctx.send("❌ No tournament exists.")
        if tourney["status"] != "active": return await ctx.send("❌ Tournament is not active.")

        match = next((m for m in tourney.get("schedule", []) if m["match_id"] == match_id), None)
        if not match:
            return await ctx.send(f"❌ Match ID {match_id} does not exist.")

        is_mgr = (ctx.author.id in OWNER_IDS) or (ctx.author.guild_permissions.administrator) or (str(ctx.author.id) in tourney.get("managers", []))
        # Managers launch any match; owners launch any match their team is in.
        if not owner_can_launch(tourney, match, ctx.author.id, is_mgr):
            return await ctx.send("❌ You can only launch matches **your team** is playing in. (Managers can launch any.)")
        if match["status"] == "locked":
            return await ctx.send(f"❌ Match {match_id} isn't ready — its teams depend on earlier results. Try `cvt bracket`.")
        if match["status"] != "pending":
            return await ctx.send(f"❌ Match {match_id} is already completed.")
        ok, gate_msg = match_order_gate(tourney, match)
        if not ok:
            return await ctx.send(gate_msg)
        busy = _channel_busy_msg(ctx.channel.id)
        if busy:
            return await ctx.send(busy)

        r_label = f"Round {match['round']}" if isinstance(match['round'], int) else match['round']
        await ctx.send(f"🚀 **Launching Match {match['match_id']} ({r_label})...**\n<@{ctx.author.id}> — make sure your opponent is here to pick their XI.")
        self.bot.dispatch("start_tournament_match", ctx.channel, ctx.author.id, tourney, match)

    @tournament.command(name="fixtures", aliases=["fx"], help="View a team's fixtures & results (defaults to your own team).\nUsage: tournament fixtures [team name]")
    async def t_fixtures(self, ctx, *, team_name: str = None):
        server_id = str(ctx.guild.id)
        tourney = get_server_tournament(server_id)
        if not tourney: return await ctx.send("❌ No tournament exists.")
        if team_name:
            team = self._team_by_ref(ctx, tourney, team_name)
            if not team:
                import difflib as _dl
                close = _dl.get_close_matches(team_name, [t["name"] for t in tourney["teams"]], n=1, cutoff=0.5)
                team = next((t for t in tourney["teams"] if t["name"] == close[0]), None) if close else None
            if not team:
                return await ctx.send(f"❌ Team **{team_name}** not found.")
        else:
            team = next((t for t in tourney["teams"] if t.get("owner_id") == str(ctx.author.id)), None)
            if not team:
                return await ctx.send("❌ You don't own a team here. Specify a team: `cvt fixtures <team name>`.")
        from league.tournament_manager import build_fixtures_view
        view = build_fixtures_view(tourney, team["name"])
        embed = build_team_fixtures_embed(tourney, team["name"])
        if view:
            await ctx.send(embed=embed, view=view)
        else:
            await ctx.send(embed=embed)

    @tournament.command(name="h2h", aliases=["versus", "matchup", "headtohead"],
                        help="Check the match(es) between two teams — status, score, both owners tagged.\n"
                             "Usage: tournament h2h \"<team>\"  → your team vs <team>\n"
                             "       tournament h2h \"<team1>\" \"<team2>\"  → any two teams\n"
                             "@owner mentions work in place of either name too.\n"
                             "(Note: `vs` is taken by the Conquest League `challenge` command.)")
    async def t_h2h(self, ctx, team_a: str, team_b: str = None):
        server_id = str(ctx.guild.id)
        tourney = get_server_tournament(server_id)
        if not tourney: return await ctx.send("❌ No tournament exists.")

        def _resolve(token):
            token = token.strip()
            mm = re.fullmatch(r"<@!?(\d+)>", token)
            if mm:
                return next((t for t in tourney["teams"] if t.get("owner_id") == mm.group(1)), None)
            team = next((t for t in tourney["teams"] if t["name"].lower() == token.lower()), None)
            if team:
                return team
            close = difflib.get_close_matches(token, [t["name"] for t in tourney["teams"]], n=1, cutoff=0.5)
            return next((t for t in tourney["teams"] if t["name"] == close[0]), None) if close else None

        if team_b is None:
            opp = _resolve(team_a)
            if not opp:
                return await ctx.send(f"❌ Team **{team_a}** not found.")
            mine = next((t for t in tourney["teams"] if t.get("owner_id") == str(ctx.author.id)), None)
            if not mine:
                return await ctx.send("❌ You don't own a team here — check two specific teams: `cvt vs \"<team1>\" \"<team2>\"`.")
            if mine["name"] == opp["name"]:
                return await ctx.send("❌ That's your own team.")
            t1, t2 = mine, opp
        else:
            t1 = _resolve(team_a)
            if not t1: return await ctx.send(f"❌ Team **{team_a}** not found.")
            t2 = _resolve(team_b)
            if not t2: return await ctx.send(f"❌ Team **{team_b}** not found.")
            if t1["name"] == t2["name"]:
                return await ctx.send("❌ Pick two different teams.")

        from league.tournament_manager import build_h2h_embed
        await ctx.send(embed=build_h2h_embed(tourney, t1["name"], t2["name"]))

    @tournament.command(name="tbecs_ad", aliases=["ad_add", "tbecs_ad_add", "add_ad"],
                        help="[MANAGER] Add a TBECS ad shown at every innings end.\n"
                             "Ads can be multi-line with links. Three ways to add:\n"
                             "• Reply to the ad message with `cvt tbecs_ad`\n"
                             "• Bare `cvt tbecs_ad` → the bot asks for the ad as your next message\n"
                             "• `cvt tbecs_ad <text>` for a quick one-liner")
    async def t_tbecs_ad(self, ctx, *, message: str = None):
        if not self._is_ad_manager(ctx):
            return await ctx.send("❌ Managers only.")
        from league.tbecs_manager import add_tbecs_ad
        # Reply-capture: `cvt tbecs_ad` as a reply saves the replied-to message verbatim
        # the reliable path for pre-composed multi-line ads with links/formatting.
        if message is None and ctx.message.reference and ctx.message.reference.message_id:
            try:
                ref = await ctx.channel.fetch_message(ctx.message.reference.message_id)
                message = ref.content
            except Exception:
                return await ctx.send("❌ Couldn't read the replied-to message — try again.")
        # Next-message capture: bare `cvt tbecs_ad` waits for the full ad as its own message.
        if message is None:
            await ctx.send("📝 Send the ad as your **next message** — multiple lines and links are fine. (5 min, `cancel` to abort)")
            def check(m):
                return m.author.id == ctx.author.id and m.channel.id == ctx.channel.id
            try:
                reply = await self.bot.wait_for("message", timeout=300.0, check=check)
            except asyncio.TimeoutError:
                return await ctx.send("⌛ Timed out — no ad added.")
            if reply.content.strip().lower() == "cancel":
                return await ctx.send("❌ Cancelled — no ad added.")
            message = reply.content
        _ok, msg, _ = add_tbecs_ad(str(ctx.guild.id), message)
        await ctx.send(msg)

    @tournament.command(name="tbecs_ads", aliases=["ad_list", "tbecs_ad_list", "ads"],
                        help="[MANAGER] List this server's TBECS ads.\nUsage: tournament tbecs_ads")
    async def t_tbecs_ads(self, ctx):
        if not self._is_ad_manager(ctx):
            return await ctx.send("❌ Managers only.")
        from league.tbecs_manager import get_tbecs_ads
        ads = get_tbecs_ads(str(ctx.guild.id))
        if not ads:
            return await ctx.send("ℹ️ No TBECS ads set. Add one with `cvt tbecs_ad <message>`.")
        buf = f"📢 **TBECS Ads ({len(ads)})** — shown at every innings end:\n"
        for i, a in enumerate(ads, 1):
            flat = " ⏎ ".join(x.strip() for x in a.splitlines() if x.strip())   # one line per ad in the list
            ln = f"**#{i}** — {flat if len(flat) <= 150 else flat[:147] + '…'}\n"
            if len(buf) + len(ln) > 1990:   # Discord's 2000-char message limit
                await ctx.send(buf)
                buf = ""
            buf += ln
        if buf.strip():
            await ctx.send(buf)

    @tournament.command(name="tbecs_ad_remove", aliases=["ad_remove", "ad_del", "remove_ad"],
                        help="[MANAGER] Remove a TBECS ad by its number.\nUsage: tournament tbecs_ad_remove <n>")
    async def t_tbecs_ad_remove(self, ctx, index: int):
        if not self._is_ad_manager(ctx):
            return await ctx.send("❌ Managers only.")
        from league.tbecs_manager import remove_tbecs_ad
        _ok, msg = remove_tbecs_ad(str(ctx.guild.id), index)
        await ctx.send(msg)

    @tournament.command(name="tbecs_ad_clear", aliases=["ad_clear", "clear_ads"],
                        help="[MANAGER] Remove ALL TBECS ads for this server.\nUsage: tournament tbecs_ad_clear")
    async def t_tbecs_ad_clear(self, ctx):
        if not self._is_ad_manager(ctx):
            return await ctx.send("❌ Managers only.")
        from league.tbecs_manager import clear_tbecs_ads
        _n, msg = clear_tbecs_ads(str(ctx.guild.id))
        await ctx.send(msg)

    @tournament.command(name="fix_logos", aliases=["repair_logos", "shrink_logos"],
                        help="[MANAGER] Shrink any oversized uploaded team/scoreboard logos and save immediately.\n"
                             "Run this if the bot reports a MongoDB 'document too large' save error.\n"
                             "Usage: tournament fix_logos")
    async def t_fix_logos(self, ctx):
        server_id = str(ctx.guild.id)
        tourney = get_server_tournament(server_id)
        if not tourney: return await ctx.send("❌ No tournament exists.")
        is_mgr = (ctx.author.id in OWNER_IDS) or ctx.author.guild_permissions.administrator or (str(ctx.author.id) in tourney.get("managers", []))
        if not is_mgr: return await ctx.send("❌ Managers only.")
        fixed, dropped = sanitize_stored_logos(tourney)
        save_tournament(tourney)
        if not fixed and not dropped:
            return await ctx.send("✅ No oversized logos found — every logo is already within the size cap. If saves are still failing, the oversized data may be a one-time-only large field elsewhere; contact the bot owner.")
        parts = []
        if fixed: parts.append(f"🖼️ shrank **{fixed}** logo(s)")
        if dropped: parts.append(f"🗑️ dropped **{dropped}** unreadable oversized logo(s)")
        await ctx.send(f"✅ Repair complete — {' · '.join(parts)}. Tournament saved successfully.")

    @tournament.command(name="tbecs_ad_preview", aliases=["ad_preview", "preview_ads"],
                        help="[MANAGER] Preview the ads exactly as they'll appear at an innings end.\nUsage: tournament tbecs_ad_preview")
    async def t_tbecs_ad_preview(self, ctx):
        if not self._is_ad_manager(ctx):
            return await ctx.send("❌ Managers only.")
        from league.tbecs_manager import build_tbecs_ad_embeds
        embeds = build_tbecs_ad_embeds(str(ctx.guild.id))
        if not embeds:
            return await ctx.send("ℹ️ No TBECS ads set. Add one with `cvt tbecs_ad`.")
        await ctx.send("👀 **Preview** — this is what shows at every innings end:", embeds=embeds[:10])

    @tournament.command(name="tbecs_assign_homes", aliases=["assign_homes", "random_homes"],
                        help="[MANAGER] Randomly assign a home stadium + fixed home pitch to every team that hasn't set one.\n"
                             "Teams that already ran set_home_stadium keep their choice.\nUsage: tournament tbecs_assign_homes")
    async def t_tbecs_assign_homes(self, ctx):
        server_id = str(ctx.guild.id)
        tourney = get_server_tournament(server_id)
        from league.tbecs_manager import is_tbecs_tournament, tbecs_assign_random_homes
        if not is_tbecs_tournament(tourney):
            return await ctx.send("❌ No TBECS tournament in this server.")
        is_mgr = (ctx.author.id in OWNER_IDS) or ctx.author.guild_permissions.administrator or (str(ctx.author.id) in tourney.get("managers", []))
        if not is_mgr:
            return await ctx.send("❌ Managers only.")
        if tourney["status"] != "registration":
            return await ctx.send("❌ Home grounds are locked once the tournament starts.")
        n, lines = tbecs_assign_random_homes(tourney)
        if not n:
            return await ctx.send("✅ Every team already has a home stadium & pitch — nothing to assign.")
        save_tournament(tourney)
        buf = f"🏟️ **Assigned {n} random home ground(s)** (unique stadium, random fixed pitch):\n"
        for ln in lines:
            if len(buf) + len(ln) + 1 > 1990:
                await ctx.send(buf); buf = ""
            buf += ln + "\n"
        if buf.strip():
            await ctx.send(buf)

    @tournament.command(name="tbecs_teams", aliases=["all_teams", "team_list", "tteams"],
                        help="Page through every TBECS team: owner, group, squad state, and whether their home ground+pitch is registered.\nUsage: tournament tbecs_teams")
    async def t_tbecs_teams(self, ctx):
        tourney = get_server_tournament(str(ctx.guild.id))
        from league.tbecs_manager import is_tbecs_tournament, build_tbecs_team_pages, TbecsTeamsView
        if not is_tbecs_tournament(tourney):
            return await ctx.send("❌ No TBECS tournament in this server.")
        pages = build_tbecs_team_pages(tourney)
        view = TbecsTeamsView(pages)
        await ctx.send(embed=pages[0], view=view)

    @tournament.command(name="tbecs_next", aliases=["next_stage", "next_round"],
                        help="[OWNER] Generate the next TBECS stage (Super 20 → QFs → SFs → Final).\n"
                             "Refuses while the current stage has pending matches. Stages NEVER advance on their own.\n"
                             "Usage: tournament tbecs_next")
    async def t_tbecs_next(self, ctx):
        if ctx.author.id not in OWNER_IDS:
            return await ctx.send("❌ Owner only.")
        server_id = str(ctx.guild.id)
        tourney = get_server_tournament(server_id)
        from league.tbecs_manager import is_tbecs_tournament, tbecs_generate_next
        if not is_tbecs_tournament(tourney):
            return await ctx.send("❌ No TBECS tournament in this server.")
        ok, msg = tbecs_generate_next(tourney)
        if ok:
            assign_tournament_conditions(tourney)   # fill pitch/weather on the new fixtures
            save_tournament(tourney)
        await ctx.send(msg)

    @tournament.command(name="force_result", help="[MANAGER] Manually set match result.\nUsage: tournament force_result <id> <winner> <t1_r> <t1_w> <t1_b> <t2_r> <t2_w> <t2_b>")
    async def t_force_result(self, ctx, match_id: int, winner_team: str, t1_runs: int, t1_wkts: int, t1_balls: int, t2_runs: int, t2_wkts: int, t2_balls: int):
        server_id = str(ctx.guild.id)
        tourney = get_server_tournament(server_id)
        
        is_mgr = (ctx.author.id in OWNER_IDS) or (ctx.author.guild_permissions.administrator) or (tourney and str(ctx.author.id) in tourney.get("managers", []))
        if not tourney: return await ctx.send("❌ No tournament exists.")
        if not is_mgr: return await ctx.send("❌ Managers only.")
        
        match_data = next((m for m in tourney.get("schedule", []) if m["match_id"] == match_id), None)
        if not match_data: return await ctx.send(f"❌ Match ID {match_id} does not exist.")
        if match_data["status"] == "completed": return await ctx.send(f"❌ Match {match_id} is already completed.")
        if match_data["status"] == "locked":
            return await ctx.send(f"❌ Match {match_id} is **locked** — its teams aren't decided yet (waiting on earlier results).")

        # Normalize winner to the actual team name (or TIE) so bracket progression matches reliably
        w_in = (winner_team or "").strip().lower()
        if w_in == "tie":
            winner_team, loser_team = "TIE", None
        elif w_in in (str(match_data.get("team1", "")).lower(), str(match_data.get("team2", "")).lower()):
            winner_team = match_data["team1"] if w_in == str(match_data["team1"]).lower() else match_data["team2"]
            loser_team = match_data["team2"] if winner_team == match_data["team1"] else match_data["team1"]
        else:
            return await ctx.send(f"❌ Winner must be **{match_data['team1']}**, **{match_data['team2']}**, or **TIE**.")

        match_data["status"] = "completed"
        match_data["result"] = {
            "winner": winner_team, "loser": loser_team,
            "format_overs": tourney.get("format_overs", 20),
            "t1_runs": t1_runs, "t1_wickets": t1_wkts, "t1_balls": t1_balls,
            "t2_runs": t2_runs, "t2_wickets": t2_wkts, "t2_balls": t2_balls
        }
        tourney["current_match_idx"] += 1
        # Advance the ACL bracket / Super Cup / IPL playoffs / custom stages if applicable
        if tourney.get("tournament_type") == "acl":
            _acl_try_advance(tourney)
        elif tourney.get("tournament_type") == "ipl":
            ipl_try_advance(tourney)
        elif tourney.get("tournament_type") == "custom":
            custom_try_advance(tourney)
            assign_tournament_conditions(tourney)
        save_tournament(tourney)
        extra = "\n🏆 Bracket updated — `cv tournament bracket` to view." if tourney.get("tournament_type") == "acl" else "\nPoints Table and NRR updated."
        await ctx.send(f"✅ **Match {match_id} forcefully completed!**\nWinner: **{winner_team}**{extra}")

    @tournament.command(name="cancel_match", aliases=["cancel", "redo", "redo_match"], help="[MANAGER] Cancel a completed match so it can be replayed.\nUsage: tournament cancel_match <match_id>")
    async def t_cancel_match(self, ctx, match_id: int):
        server_id = str(ctx.guild.id)
        tourney = get_server_tournament(server_id)
        is_mgr = (ctx.author.id in OWNER_IDS) or (ctx.author.guild_permissions.administrator) or (tourney and str(ctx.author.id) in tourney.get("managers", []))
        if not tourney: return await ctx.send("❌ No tournament exists.")
        if not is_mgr: return await ctx.send("❌ Managers only.")
        _ok, msg = revert_tournament_match(tourney, match_id)
        await ctx.send(msg)

    @tournament.command(name="repair_schedule", aliases=["fix_schedule", "fix_ids"], help="[MANAGER] Fix duplicate match IDs in the schedule.\nUsage: tournament repair_schedule")
    async def t_repair_schedule(self, ctx):
        server_id = str(ctx.guild.id)
        tourney = get_server_tournament(server_id)
        is_mgr = (ctx.author.id in OWNER_IDS) or (ctx.author.guild_permissions.administrator) or (tourney and str(ctx.author.id) in tourney.get("managers", []))
        if not tourney: return await ctx.send("❌ No tournament exists.")
        if not is_mgr: return await ctx.send("❌ Managers only.")
        _changed, msg = repair_tournament_schedule(tourney)
        await ctx.send(msg)

    @tournament.command(name="repair_custom", aliases=["fix_custom", "custom_repair", "rebuild_custom"], help="[MANAGER] Custom tournaments: strip matches a foreign generator added (e.g. generate_knockouts) and rebuild the schedule from the custom config.\nUsage: tournament repair_custom")
    async def t_repair_custom(self, ctx):
        server_id = str(ctx.guild.id)
        tourney = get_server_tournament(server_id)
        is_mgr = (ctx.author.id in OWNER_IDS) or (ctx.author.guild_permissions.administrator) or (tourney and str(ctx.author.id) in tourney.get("managers", []))
        if not tourney: return await ctx.send("❌ No tournament exists.")
        if not is_mgr: return await ctx.send("❌ Managers only.")
        if tourney.get("tournament_type") != "custom":
            return await ctx.send("❌ This command is for **Custom** tournaments only.")
        _ok, msg = custom_repair_schedule(tourney)
        await ctx.send(msg)

    @tournament.command(name="convert_custom", aliases=["adopt_custom", "make_custom", "add_stage"], help="[MANAGER] Turn a played Round Robin into a Custom tournament: top <N> go to a fresh round robin, top <K> of that to a seeded knockout.\nUsage: tournament convert_custom <qualifiers> [knockout_qualifiers] [carry]\nAdd `carry` to bring each qualifier's league points into stage 2 instead of starting at zero.")
    async def t_convert_custom(self, ctx, qualify: int, ko_qualify: int = 4, carry: str = ""):
        server_id = str(ctx.guild.id)
        tourney = get_server_tournament(server_id)
        is_mgr = (ctx.author.id in OWNER_IDS) or (ctx.author.guild_permissions.administrator) or (tourney and str(ctx.author.id) in tourney.get("managers", []))
        if not tourney: return await ctx.send("❌ No tournament exists.")
        if not is_mgr: return await ctx.send("❌ Managers only.")

        carry_points = carry.strip().lower() in ("carry", "carry_points", "keep", "true", "yes")
        n_teams = len([t for t in tourney.get("teams", []) if t.get("name") != "BYE"])
        strays = [m for m in tourney.get("schedule", []) if not isinstance(m.get("round"), int)]
        view = SquadConfirmView(ctx.author.id)
        warn = f"\n• 🗑️ Deletes **{len(strays)}** already-generated knockout match(es): " + \
               ", ".join(f"**{m.get('round')}**" for m in strays) if strays else ""
        prompt = await ctx.send(
            f"⚠️ Convert **{tourney['name']}** into a **Custom tournament**?\n"
            f"• Your played league becomes **Stage 1** — no result is touched or replayed\n"
            f"• Top **{qualify}** of {n_teams} go into a fresh single round robin\n"
            f"• Top **{ko_qualify}** of those enter a seeded knockout{warn}\n"
            f"\nStage 2 " + ("**carries** each qualifier's league points forward."
                             if carry_points else
                             "starts on **zero points** (add `carry` to bring them forward)."), view=view)
        await view.wait()
        if not view.value:
            return await prompt.edit(content="❌ Conversion cancelled — tournament left as-is.", view=None)

        ok, msg = adopt_league_as_custom(tourney, qualify, ko_qualify, carry_points=carry_points)
        await prompt.edit(content=msg if len(msg) <= 2000 else msg[:1990] + " …", view=None)
        if not ok:
            return
        await ctx.send("▶️ `cv tournament status` for the new schedule · `cv tournament play_next` to start Stage 2.")

    @tournament.command(name="generate_knockouts", help="[MANAGER] Generate Knockouts (Semi-Finals) for Top 4 teams.\nUsage: tournament generate_knockouts")
    async def t_generate_knockouts(self, ctx):
        server_id = str(ctx.guild.id)
        tourney = get_server_tournament(server_id)
        is_mgr = (ctx.author.id in OWNER_IDS) or (ctx.author.guild_permissions.administrator) or (tourney and str(ctx.author.id) in tourney.get("managers", []))
        if not tourney: return await ctx.send("❌ No tournament exists.")
        if not is_mgr: return await ctx.send("❌ Managers only.")
        if tourney["status"] != "active": return await ctx.send("❌ Tournament is not active.")
        if tourney.get("tournament_type") == "acl":
            return await ctx.send("❌ This is an ACL tournament. Use `cv tournament generate_playoffs` (alias `gp`) instead.")
        if tourney.get("tournament_type") == "custom":
            return await ctx.send("❌ This is a Custom tournament — its stages and playoffs generate automatically from your config.")

        gs_matches = [m for m in tourney["schedule"] if isinstance(m.get("round"), int)]
        if any(m["status"] == "pending" for m in gs_matches):
            return await ctx.send("❌ Cannot generate knockouts until all Group Stage matches are completed.")
            
        if any(not isinstance(m.get("round"), int) for m in tourney["schedule"]):
            return await ctx.send("❌ Knockouts have already been generated.")
            
        standings = get_tournament_standings(tourney)
        real_teams = [t[0] for t in standings if t[0] != "BYE"]
        
        if len(real_teams) < 4:
            return await ctx.send("❌ Need at least 4 teams to play Semi-Finals.")
            
        top4 = real_teams[:4]
        
        _base = _tm_next_mid(tourney)
        sf1 = {"match_id": _base, "round": "Semi-Final 1", "stage": "knockout", "team1": top4[0], "team2": top4[3], "status": "pending", "result": None}
        sf2 = {"match_id": _base + 1, "round": "Semi-Final 2", "stage": "knockout", "team1": top4[1], "team2": top4[2], "status": "pending", "result": None}
        
        tourney["schedule"].extend([sf1, sf2])
        save_tournament(tourney)
        
        await ctx.send(f"🔥 **Knockout Stage Set!**\n**Semi-Final 1:** {top4[0]} vs {top4[3]}\n**Semi-Final 2:** {top4[1]} vs {top4[2]}\n\nUse `cv tournament play_next` to begin!")

    @tournament.command(name="generate_finals", aliases=["gf", "finals"], help="[MANAGER] Generate the Final for the Top 2 teams. (Double Round Robin only)\nUsage: tournament generate_finals")
    async def t_generate_finals(self, ctx):
        server_id = str(ctx.guild.id)
        tourney = get_server_tournament(server_id)
        is_mgr = (ctx.author.id in OWNER_IDS) or (ctx.author.guild_permissions.administrator) or (tourney and str(ctx.author.id) in tourney.get("managers", []))
        if not tourney: return await ctx.send("❌ No tournament exists.")
        if not is_mgr: return await ctx.send("❌ Managers only.")
        if tourney["status"] != "active": return await ctx.send("❌ Tournament is not active.")
        if tourney.get("tournament_type") != "double_round_robin":
            return await ctx.send("❌ This command is for **Double Round Robin** tournaments only. Use `cvt generate_knockouts` for Round Robin, or `cvt generate_playoffs` for ACL.")

        gs_matches = [m for m in tourney["schedule"] if isinstance(m.get("round"), int)]
        if any(m["status"] == "pending" for m in gs_matches):
            return await ctx.send("❌ Cannot generate the Final until all league matches are completed.")

        if any(not isinstance(m.get("round"), int) for m in tourney["schedule"]):
            return await ctx.send("❌ The Final has already been generated.")

        standings = get_tournament_standings(tourney)
        real_teams = [t[0] for t in standings if t[0] != "BYE"]

        if len(real_teams) < 2:
            return await ctx.send("❌ Need at least 2 teams to play a Final.")

        top2 = real_teams[:2]

        final = {"match_id": _tm_next_mid(tourney), "round": "Final", "stage": "knockout", "team1": top2[0], "team2": top2[1], "status": "pending", "result": None}
        tourney["schedule"].append(final)
        save_tournament(tourney)

        await ctx.send(f"🏆 **The Final is Set!**\n**{top2[0]}** (1st) vs **{top2[1]}** (2nd)\n\nUse `cv tournament play_next` to begin!")

    @tournament.command(name="generate_playoffs", aliases=["gp", "playoffs"], help="[MANAGER] Generate the ACL Top-6 Playoffs.\nUsage: tournament generate_playoffs")
    async def t_generate_playoffs(self, ctx):
        server_id = str(ctx.guild.id)
        tourney = get_server_tournament(server_id)
        is_mgr = (ctx.author.id in OWNER_IDS) or (ctx.author.guild_permissions.administrator) or (tourney and str(ctx.author.id) in tourney.get("managers", []))
        if not tourney: return await ctx.send("❌ No tournament exists.")
        if not is_mgr: return await ctx.send("❌ Managers only.")
        t_type = tourney.get("tournament_type")
        if t_type != "acl":
            return await ctx.send("❌ This command is for **ACL** tournaments only.")
        if tourney["status"] != "active": return await ctx.send("❌ Tournament is not active.")

        ok, msg = acl_generate_playoffs(tourney)
        if not ok:
            return await ctx.send(msg)
        shield = tourney.get("league_shield")
        await ctx.send(
            content=f"🏆 **ACL PLAYOFFS ARE SET!**\n🛡️ **{shield}** finished #1 — League Shield Winner, straight into the **Super Cup**.\nThe Top 6 now fight for the ACL Trophy. Owners: `cv tournament fixtures` to find your match.",
            embed=acl_bracket_embed(tourney),
        )

    @tournament.command(name="bracket", aliases=["br"], help="View the Playoffs bracket (ACL / Conquest).\nUsage: tournament bracket")
    async def t_bracket(self, ctx):
        server_id = str(ctx.guild.id)
        tourney = get_server_tournament(server_id)
        if not tourney: return await ctx.send("❌ No tournament exists.")
        t_type = tourney.get("tournament_type")
        if t_type == "rating":
            from league.rating_league import _rating_get
            if not _rating_get(tourney, "Semi-Final 1"):
                return await ctx.send("ℹ️ Playoffs not generated yet — a manager runs `cvt end_league` once teams have played enough games.")
            return await ctx.send(embed=rating_bracket_embed(tourney))
        if t_type != "acl":
            return await ctx.send("❌ The bracket view is for **ACL/Conquest** tournaments. Use `cv tournament standings` or `cv tournament status`.")
        if not _acl_get(tourney, "Qualifier"):
            return await ctx.send("ℹ️ The Playoffs haven't been generated yet. A Manager runs `cv tournament generate_playoffs` once all 91 league games are done.")
        await ctx.send(embed=acl_bracket_embed(tourney))

    # Conquest League: open play, ladder, trades, credits & boosts
    @tournament.command(name="challenge", aliases=["chal", "play_open", "vs"], help="[Conquest/OWNER] Challenge another team to a ladder match — play anyone available.\nUsage: tournament challenge \"<team>\"")
    async def t_challenge(self, ctx, *, team_name: str):
        server_id = str(ctx.guild.id)
        tourney = get_server_tournament(server_id)
        if not tourney: return await ctx.send("❌ No tournament exists.")
        if not is_rating_tournament(tourney):
            return await ctx.send("❌ Open challenges are a **Conquest League** feature.")
        if tourney["status"] != "active": return await ctx.send("❌ The league isn't live yet.")
        my = next((t for t in tourney["teams"] if t.get("owner_id") == str(ctx.author.id)), None)
        is_mgr = (ctx.author.id in OWNER_IDS) or ctx.author.guild_permissions.administrator or (str(ctx.author.id) in tourney.get("managers", []))
        opp = self._team_by_ref(ctx, tourney, team_name) or next((t for t in tourney["teams"] if t["name"].lower() == team_name.strip().lower()), None)
        if not opp: return await ctx.send(f"❌ Team **{team_name}** not found.")
        if not my and not is_mgr:
            return await ctx.send("❌ You don't own a team here. (Managers can launch any pairing.)")
        if my and my["name"] == opp["name"]:
            return await ctx.send("❌ You can't challenge your own team.")
        if my is None:  # manager launching - needs both teams named? default: pick opp only is ambiguous
            return await ctx.send("❌ Owners challenge with `cvt challenge \"<team>\"`. Managers: use `cvt play <id>` after a challenge, or own a team.")
        for tm in (my, opp):
            if any(len(t.get("squad", [])) < 2 for t in (my, opp)):
                return await ctx.send("❌ Both teams need submitted squads.")
        # Playoffs generated -> ladder is closed.
        from league.rating_league import RATING_KO_STAGES
        if any(m.get("stage") in RATING_KO_STAGES for m in tourney.get("schedule", [])):
            return await ctx.send("❌ The ladder is closed — the playoffs have begun.")
        # Check the channel BEFORE create_open_match - a refusal after it would leave a
        # phantom pending fixture on the ladder that nobody asked for.
        busy = _channel_busy_msg(ctx.channel.id)
        if busy:
            return await ctx.send(busy)
        m = create_open_match(tourney, my["name"], opp["name"])
        tourney.setdefault("schedule", []).append(m)
        save_tournament(tourney)
        await ctx.send(f"⚔️ **Ladder Challenge!** **{my['name']}** vs **{opp['name']}** — Match #{m['match_id']}.\n<@{ctx.author.id}> vs <@{opp['owner_id']}>, get ready to pick your XIs!")
        self.bot.dispatch("start_tournament_match", ctx.channel, ctx.author.id, tourney, m)

    @tournament.command(name="ratings", aliases=["ladder", "elo"], help="[Conquest] The live rating ladder.\nUsage: tournament ratings")
    async def t_ratings(self, ctx):
        server_id = str(ctx.guild.id)
        tourney = get_server_tournament(server_id)
        if not tourney: return await ctx.send("❌ No tournament exists.")
        if not is_rating_tournament(tourney):
            return await ctx.send("❌ The rating ladder is a **Conquest League** feature. Use `cvt standings`.")
        await ctx.send(embed=rating_board_embed(tourney))

    @tournament.command(name="end_league", aliases=["endleague", "finish_league"], help="[MANAGER/Conquest] Close the ladder and generate the Top-4 playoffs.\nUsage: tournament end_league")
    async def t_end_league(self, ctx):
        server_id = str(ctx.guild.id)
        tourney = get_server_tournament(server_id)
        if not tourney: return await ctx.send("❌ No tournament exists.")
        if not is_rating_tournament(tourney):
            return await ctx.send("❌ `end_league` is for the **Conquest League**.")
        is_mgr = (ctx.author.id in OWNER_IDS) or ctx.author.guild_permissions.administrator or (str(ctx.author.id) in tourney.get("managers", []))
        if not is_mgr: return await ctx.send("❌ Managers only.")
        ok, msg = generate_rating_playoffs(tourney)
        if not ok:
            return await ctx.send(msg)
        seeds = tourney.get("playoff_seeds", [])
        await ctx.send(
            content=(f"🏆 **{tourney['name']} PLAYOFFS ARE SET!**\nTop 4 by rating: {' · '.join(f'**{s}**' for s in seeds)}\n"
                     f"The ladder is now closed. Owners: `cvt fixtures`/`cvt play <id>` your semis."),
            embed=rating_bracket_embed(tourney),
        )

    @tournament.command(name="trade", help="[OWNER] Propose a player-for-player trade (both owners + a manager confirm).\nUsage: tournament trade \"<other team>\" | <my player>, ... | <their player>, ...")
    async def t_trade(self, ctx, *, spec: str):
        server_id = str(ctx.guild.id)
        tourney = get_server_tournament(server_id)
        if not tourney: return await ctx.send("❌ No tournament exists.")
        if tourney["status"] not in ("active", "registration"):
            return await ctx.send("❌ Trades are only allowed while the tournament is running.")
        parts = [s.strip() for s in spec.split("|")]
        if len(parts) != 3:
            return await ctx.send("❌ Format: `cvt trade \"<other team>\" | <my players> | <their players>`\n"
                                  "Players comma-separated. Example: `cvt trade \"Team B\" | Rohit, Bumrah | Kohli`")
        other_name, my_raw, their_raw = parts
        other_name = other_name.strip().strip('"')
        my_team = next((t for t in tourney["teams"] if t.get("owner_id") == str(ctx.author.id)), None)
        is_mgr = (ctx.author.id in OWNER_IDS) or ctx.author.guild_permissions.administrator or (str(ctx.author.id) in tourney.get("managers", []))
        if not my_team and not is_mgr:
            return await ctx.send("❌ You don't own a team here.")
        other = next((t for t in tourney["teams"] if t["name"].lower() == other_name.lower()), None)
        if not other: return await ctx.send(f"❌ Team **{other_name}** not found.")
        if my_team and my_team["name"] == other["name"]:
            return await ctx.send("❌ You can't trade with yourself.")
        if my_team is None:
            return await ctx.send("❌ Only a team owner can propose a trade.")

        def _resolve(raw, squad):
            found, missing = [], []
            for nm in [x.strip() for x in raw.split(",") if x.strip()]:
                p = next((x for x in squad if x["name"].lower() == nm.lower()), None)
                if p: found.append(p)
                else: missing.append(nm)
            return found, missing
        my_players, m1 = _resolve(my_raw, my_team.get("squad", []))
        their_players, m2 = _resolve(their_raw, other.get("squad", []))
        if m1 or m2:
            return await ctx.send("❌ Not found — " + ", ".join(f"**{x}**" for x in m1 + m2) +
                                  f"\n(check each player is in the right squad: yours = {my_team['name']}, theirs = {other['name']})")
        if not my_players or not their_players:
            return await ctx.send("❌ Both sides must send at least one player.")
        # squad-size + live-match guards
        min_s = tourney.get("min_squad", 11)
        if len(my_team["squad"]) - len(my_players) + len(their_players) < min_s:
            return await ctx.send(f"❌ **{my_team['name']}** would fall below the {min_s}-player minimum.")
        if len(other["squad"]) - len(their_players) + len(my_players) < min_s:
            return await ctx.send(f"❌ **{other['name']}** would fall below the {min_s}-player minimum.")
        for tm in (my_team, other):
            for cid, mt in list(active_games.items()):
                if getattr(mt, "tournament_server_id", None) == server_id and tm["name"] in (mt.team1.get("name"), mt.team2.get("name")):
                    return await ctx.send(f"❌ **{tm['name']}** is in a live match right now — finish it before trading.")

        give = ", ".join(f"**{p['name']}**" for p in my_players)
        get = ", ".join(f"**{p['name']}**" for p in their_players)
        summary = f"🔁 **Trade proposal**\n**{my_team['name']}** sends: {give}\n**{other['name']}** sends: {get}"
        # Owner B confirmation, then manager approval, both via SquadConfirmView.
        vb = SquadConfirmView(int(other["owner_id"]))
        pb = await ctx.send(summary + f"\n\n<@{other['owner_id']}> — do you **accept** this trade?", view=vb)
        await vb.wait()
        if not vb.value:
            return await pb.edit(content=summary + "\n\n❌ The other owner declined (or it timed out).", view=None)
        # manager approval - any manager/admin may approve (custom interaction check)
        mgr_ids = set(tourney.get("managers", [])) | {str(i) for i in OWNER_IDS}
        vm = SquadConfirmView(None)
        async def _mgr_check(inter):
            allowed = (str(inter.user.id) in mgr_ids) or inter.user.guild_permissions.administrator
            if not allowed:
                await inter.response.send_message("❌ A manager must approve this trade.", ephemeral=True)
            return allowed
        vm.interaction_check = _mgr_check
        pm = await ctx.send(summary + "\n\n🧑‍⚖️ A **manager** must approve — accept to finalise.", view=vm)
        await vm.wait()
        if not vm.value:
            return await pm.edit(content=summary + "\n\n❌ No manager approved (or it timed out).", view=None)
        # execute
        for p in my_players:
            my_team["squad"].remove(p); other["squad"].append(p)
        for p in their_players:
            other["squad"].remove(p); my_team["squad"].append(p)
        # scrub traded-away players from each team's default XI / impact
        def _scrub(team, gone):
            names = {p["name"] for p in gone}
            if team.get("default_xi") and any(n in names for n in team["default_xi"]):
                team.pop("default_xi", None); team.pop("default_captain", None)
            if team.get("default_impact"):
                team["default_impact"] = [n for n in team["default_impact"] if n not in names]
        _scrub(my_team, my_players); _scrub(other, their_players)
        save_tournament(tourney)
        await pm.edit(content=summary + "\n\n✅ **Trade complete!** Squads updated.", view=None)

    @tournament.command(name="boost", help="[OWNER] Spend credits to boost a squad player's bat/bowl.\nUsage: tournament boost \"<player>\" <bat|bowl>")
    async def t_boost(self, ctx, player_name: str, skill: str):
        server_id = str(ctx.guild.id)
        tourney = get_server_tournament(server_id)
        if not tourney: return await ctx.send("❌ No tournament exists.")
        team = next((t for t in tourney["teams"] if t.get("owner_id") == str(ctx.author.id)), None)
        is_mgr = (ctx.author.id in OWNER_IDS) or ctx.author.guild_permissions.administrator or (str(ctx.author.id) in tourney.get("managers", []))
        if not team:
            if is_mgr:
                return await ctx.send("❌ Managers: run boosts from the owning account, or use `cvt boost_team \"<team>\" ...` (owner-driven by design).")
            return await ctx.send("❌ You don't own a team here.")
        for cid, mt in list(active_games.items()):
            if getattr(mt, "tournament_server_id", None) == server_id and team["name"] in (mt.team1.get("name"), mt.team2.get("name")):
                return await ctx.send(f"❌ **{team['name']}** is in a live match — boost after it finishes.")
        ok, msg = apply_boost(tourney, team, player_name, skill)
        if ok:
            save_tournament(tourney)
        await ctx.send(msg)

    @tournament.command(name="credits", aliases=["cr"], help="View a team's credit balance (earn by playing — weak teams earn more).\nUsage: tournament credits [team]")
    async def t_credits(self, ctx, *, team_name: str = None):
        server_id = str(ctx.guild.id)
        tourney = get_server_tournament(server_id)
        if not tourney: return await ctx.send("❌ No tournament exists.")
        if team_name:
            team = next((t for t in tourney["teams"] if t["name"].lower() == team_name.strip().lower()), None)
        else:
            team = next((t for t in tourney["teams"] if t.get("owner_id") == str(ctx.author.id)), None)
        if not team: return await ctx.send("❌ Team not found (specify one: `cvt credits <team>`).")
        e = discord.Embed(title=f"💰 {team['name']} — Credits", color=discord.Color.gold())
        e.description = (f"**Balance: {team.get('credits', 0)}** credits\n\n"
                         f"Earn by playing — **weak teams earn more**, and beating a *stronger* team pays a big bonus. "
                         f"Spend **{BOOST_COST}** on `cvt boost` for +1 to a player (max +{BOOST_MAX_PER_PLAYER}/player, +{BOOST_MAX_PER_TEAM}/squad).")
        await ctx.send(embed=e)

    @tournament.command(name="boosts", help="View a team's applied player boosts.\nUsage: tournament boosts [team]")
    async def t_boosts(self, ctx, *, team_name: str = None):
        server_id = str(ctx.guild.id)
        tourney = get_server_tournament(server_id)
        if not tourney: return await ctx.send("❌ No tournament exists.")
        if team_name:
            team = next((t for t in tourney["teams"] if t["name"].lower() == team_name.strip().lower()), None)
        else:
            team = next((t for t in tourney["teams"] if t.get("owner_id") == str(ctx.author.id)), None)
        if not team: return await ctx.send("❌ Team not found (specify one: `cvt boosts <team>`).")
        lines, total = [], 0
        for p in team.get("squad", []):
            bb, bo = p.get("tboost_bat", 0), p.get("tboost_bowl", 0)
            if bb or bo:
                bits = []
                if bb: bits.append(f"batting +{bb}")
                if bo: bits.append(f"bowling +{bo}")
                lines.append(f"• **{p['name']}** — {', '.join(bits)}")
                total += bb + bo
        e = discord.Embed(title=f"⬆️ {team['name']} — Player Boosts",
                          description="\n".join(lines) if lines else "*No boosts applied yet.*",
                          color=discord.Color.from_rgb(90, 40, 160))
        e.set_footer(text=f"{total}/{BOOST_MAX_PER_TEAM} squad boosts used · {team.get('credits', 0)} credits left")
        await ctx.send(embed=e)

    @tournament.command(name="simulate_all", aliases=["simall"], help="[OWNER] Instantly simulate all pending tournament matches.\nUsage: tournament simulate_all")
    async def t_simulate_all(self, ctx):
        if ctx.author.id not in OWNER_IDS:
            return await ctx.send("❌ Owner only.")
        server_id = str(ctx.guild.id)
        tourney = get_server_tournament(server_id)
        if not tourney:
            return await ctx.send("❌ No tournament exists.")
        if tourney["status"] != "active":
            return await ctx.send("❌ Tournament is not active.")

        if not any(m["status"] == "pending" for m in tourney.get("schedule", [])):
            return await ctx.send("✅ No pending matches — tournament is fully simulated!")

        status_msg = await ctx.send("⚡ **Simulating all pending matches...** (playoff matches are auto-included as they unlock)")
        results = []
        injuries_log = []
        errored = set()

        # Leave injured players out of the XI; only if fewer than 11 are fit does it
        # backfill with the best injured players to make up the numbers.
        def _available(squad):
            fit = [p for p in squad if not p.get("injured")]
            if len(fit) >= 11:
                return fit
            # Too few fit players to field 11: keep EVERY fit player, then backfill with the
            # best-rated injured ones only as far as needed to reach 11 - so the picker never
            # benches a fit player in favour of a higher-rated injured one.
            hurt = sorted((p for p in squad if p.get("injured")), key=_player_overall, reverse=True)
            return fit + hurt[:max(0, 11 - len(fit))]

        # Re-scan after every match so newly-unlocked knockout matches (ACL playoffs, T20WC semis/final) get played too
        def _next_pending():
            return next((m for m in tourney.get("schedule", [])
                         if m["status"] == "pending" and m["match_id"] not in errored), None)

        while True:
            m_data = _next_pending()
            if m_data is None:
                break
            t1_data = next((t for t in tourney["teams"] if t["name"] == m_data["team1"]), None)
            t2_data = next((t for t in tourney["teams"] if t["name"] == m_data["team2"]), None)
            r_label = f"R{m_data['round']}" if isinstance(m_data['round'], int) else m_data['round']

            if not t1_data or not t2_data:
                errored.add(m_data["match_id"])
                results.append(f"M{m_data['match_id']} ({r_label}): ❌ Team not found")
                continue
            s1 = t1_data.get("squad", [])
            s2 = t2_data.get("squad", [])
            if len(s1) < 2 or len(s2) < 2:
                errored.add(m_data["match_id"])
                results.append(f"M{m_data['match_id']} ({r_label}): ❌ Squad not set")
                continue

            # Injuries carry over between simmed matches exactly like real ones. Injured
            # players sit out (filtered by _available below); their spell is counted down at
            # match COMPLETION in on_tournament_match_complete - by matches actually played,
            # not by match id - so an injured player is never fielded, even out of order.

            # XI priority: the team's saved DEFAULT XI (kept in its saved batting order,
            # when all 11 are fit) - otherwise the BEST balanced XI (top 11 by rating,
            # ≥5 who can bowl) sorted into a proper batting order.
            def _sim_roster(tdata, squad):
                fit = _available(squad)
                dxi = resolve_default_xi(tdata, fit)
                if dxi:
                    return with_captain(apply_tournament_boosts(apply_server_overrides(dxi, tourney["server_id"])))
                return with_captain(apply_tournament_boosts(_batting_order(_best_xi(apply_server_overrides(fit, tourney["server_id"])))))
            roster1 = _sim_roster(t1_data, s1)
            roster2 = _sim_roster(t2_data, s2)
            # Use the match's assigned conditions if valid; otherwise pick a fully random
            # pitch from the FULL valid set (not a tiny flat/dead-heavy list) so sims cover
            # every surface - green seamers, dustbowls, crackers, the lot.
            pitch = canonical_pitch(m_data.get("pitch")) or random.choice(ALL_PITCHES)
            weather = canonical_weather(m_data.get("weather")) or "Clear"
            t1 = {"name": m_data["team1"], "players": roster1, "color": t1_data.get("color", "#6B7280")}
            t2 = {"name": m_data["team2"], "players": roster2, "color": t2_data.get("color", "#6B7280")}

            match, _runner = _build_tournament_sim_match(
                tourney, t1, t2, pitch, weather, m_data["match_id"], ctx.author.id)

            try:
                await asyncio.to_thread(_runner, match)
            except Exception as e:
                errored.add(m_data["match_id"])
                results.append(f"M{m_data['match_id']} ({r_label}): ❌ Error: {e}")
                continue

            # Capture the full scorecard the same way a real match does, so simmed
            # matches also power `cv tournament match_scorecard` (image + text).
            # Tests are skipped: the extractor is built around two innings, and the
            # scorecard renderers have no four-innings layout to rebuild into.
            if not _tm_is_test(match):
                try:
                    match._scorecard_players = extract_scorecard_players(match)
                except Exception as _e:
                    print(f"simall scorecard extract failed M{m_data['match_id']}: {_e}")
                    match._scorecard_players = None

            # Trigger the existing stats + progression listener directly (sequential, no race)
            from league.tournament_manager import TournamentCog as _TC
            tc = self.bot.cogs.get("TournamentCog")
            if tc:
                await tc.on_tournament_match_complete(match)
            else:
                self.bot.dispatch("tournament_match_complete", match)
                await asyncio.sleep(0.5)

            # tourney dict has been updated in-place by the listener; re-fetch for fresh ref
            tourney = get_server_tournament(server_id)

            # Log this match's freshly-rolled injuries one-by-one and CONSUME them, so they
            # aren't re-announced when a real match later starts. The injured flags stay on
            # the squad, so those players sit out the next simmed match (handled above).
            _news = tourney.pop("pending_injury_news", [])
            injury_suffix = ""
            if _news:
                save_tournament(tourney)
                injuries_log.extend(_news)
                injury_suffix = "  🚑 " + ", ".join(f"{it['player']} ({it['team']}, {it['severity']}m)" for it in _news)

            if _tm_is_test(match):
                # A Test has no single innings per side, so summarise both and use the
                # engine's own verdict string (it already distinguishes a draw, a tie,
                # an innings win and a runs/wickets margin).
                results.append(
                    f"**M{m_data['match_id']}** ({r_label}): "
                    f"{t1['name']} {_test_innings_summary(match, t1['name'])} "
                    f"vs {t2['name']} {_test_innings_summary(match, t2['name'])} "
                    f"— **{match.result or 'Match Drawn'}**{injury_suffix}"
                )
            else:
                inn1, inn2 = match.innings1, match.innings2
                if inn2.total_runs >= match.target:
                    win_str = f"{inn2.batting_team['name']} won by {10 - inn2.wickets}W"
                else:
                    diff = inn1.total_runs - inn2.total_runs
                    win_str = f"{inn1.batting_team['name']} won by {diff}R"

                i1o = f"{inn1.total_balls // 6}.{inn1.total_balls % 6}"
                i2o = f"{inn2.total_balls // 6}.{inn2.total_balls % 6}"
                results.append(
                    f"**M{m_data['match_id']}** ({r_label}): "
                    f"{t1['name']} {inn1.total_runs if match.innings1.batting_team['name'] == t1['name'] else inn2.total_runs}"
                    f"/{inn1.wickets if match.innings1.batting_team['name'] == t1['name'] else inn2.wickets} "
                    f"vs {t2['name']} {inn2.total_runs if match.innings2.batting_team['name'] == t2['name'] else inn1.total_runs}"
                    f"/{inn2.wickets if match.innings2.batting_team['name'] == t2['name'] else inn1.wickets} "
                    f"— **{win_str}**{injury_suffix}"
                )

        header = f"✅ **Simulation Complete! ({len(results)} matches)**\n"
        lines = "\n".join(results)
        if len(header) + len(lines) <= 1990:
            await status_msg.edit(content=header + lines)
        else:
            # too long for one message - show a tail and post the rest in follow-ups
            await status_msg.edit(content=header + f"*(showing last results; {len(results)} total)*")
            chunk, buf = [], 0
            for ln in results:
                if buf + len(ln) + 1 > 1900:
                    await ctx.send("\n".join(chunk)); chunk, buf = [], 0
                chunk.append(ln); buf += len(ln) + 1
            if chunk:
                await ctx.send("\n".join(chunk))

        # Consolidated injury report to the injury channel (mirrors real matches; pings owners).
        if injuries_log:
            team_owners = {t["name"]: t.get("owner_id") for t in tourney.get("teams", [])}
            rep, pings = [f"🚑 **Injury Report — {len(injuries_log)} from simulated matches:**"], []
            for it in injuries_log:
                mw = "match" if it["severity"] == 1 else "matches"
                rep.append(f"• **{it['player']}** ({it['team']}) — out **{it['severity']}** {mw}")
                oid = team_owners.get(it["team"])
                if oid and oid not in pings: pings.append(oid)
            if pings: rep.append(" ".join(f"<@{u}>" for u in pings))
            inj_ch_id = tourney.get("injury_channel_id")
            inj_ch = (self.bot.get_channel(int(inj_ch_id)) if inj_ch_id else None) or ctx.channel
            chunk, buf = [], 0
            for ln in rep:
                if buf + len(ln) + 1 > 1900:
                    await inj_ch.send("\n".join(chunk)); chunk, buf = [], 0
                chunk.append(ln); buf += len(ln) + 1
            if chunk:
                await inj_ch.send("\n".join(chunk))

    @tournament.command(name="sim", aliases=["simulate", "sim_match"], help="[MANAGER] Instantly simulate ONE match (scorecard + stats saved, default XI used).\nUsage: tournament sim <match_id>")
    async def t_sim_match(self, ctx, match_id: int):
        """Single-match version of simulate_all: same headless engine, same stats/
        scorecard recording, same injury handling - for exactly one pending match.
        Uses each team's default XI when valid, else the built-in best-XI picker."""
        server_id = str(ctx.guild.id)
        tourney = get_server_tournament(server_id)
        if not tourney: return await ctx.send("❌ No tournament exists.")
        is_mgr = (ctx.author.id in OWNER_IDS) or (ctx.author.guild_permissions.administrator) or (str(ctx.author.id) in tourney.get("managers", []))
        if not is_mgr: return await ctx.send("❌ Managers only.")
        if tourney["status"] != "active": return await ctx.send("❌ Tournament is not active.")
        m_data = next((m for m in tourney.get("schedule", []) if m.get("match_id") == match_id), None)
        if not m_data: return await ctx.send(f"❌ Match #{match_id} not found.")
        if m_data["status"] == "locked":
            return await ctx.send(f"❌ Match #{match_id} isn't ready — its teams depend on earlier results.")
        if m_data["status"] != "pending":
            return await ctx.send(f"❌ Match #{match_id} is already completed.")
        ok, gate_msg = match_order_gate(tourney, m_data)
        if not ok: return await ctx.send(gate_msg)

        t1_data = next((t for t in tourney["teams"] if t["name"] == m_data["team1"]), None)
        t2_data = next((t for t in tourney["teams"] if t["name"] == m_data["team2"]), None)
        if not t1_data or not t2_data:
            return await ctx.send("❌ A team in this match no longer exists.")
        if len(t1_data.get("squad", [])) < 2 or len(t2_data.get("squad", [])) < 2:
            return await ctx.send("❌ Both teams need submitted squads first.")

        def _available(squad):
            fit = [p for p in squad if not p.get("injured")]
            if len(fit) >= 11:
                return fit
            # Too few fit players to field 11: keep EVERY fit player, then backfill with the
            # best-rated injured ones only as far as needed to reach 11 - so the picker never
            # benches a fit player in favour of a higher-rated injured one.
            hurt = sorted((p for p in squad if p.get("injured")), key=_player_overall, reverse=True)
            return fit + hurt[:max(0, 11 - len(fit))]

        # Injured players sit out (filtered by _available below); their spell is counted
        # down at match COMPLETION in on_tournament_match_complete - by matches actually
        # played, not by match id - so the picker never fields a still-injured player.

        def _sim_roster(tdata):
            fit = _available(tdata.get("squad", []))
            dxi = resolve_default_xi(tdata, fit)
            if dxi:
                return with_captain(apply_tournament_boosts(apply_server_overrides(dxi, server_id))), "default XI"
            return with_captain(apply_tournament_boosts(_batting_order(_best_xi(apply_server_overrides(fit, server_id))))), "best XI"

        roster1, src1 = _sim_roster(t1_data)
        roster2, src2 = _sim_roster(t2_data)
        pitch = canonical_pitch(m_data.get("pitch")) or random.choice(ALL_PITCHES)
        weather = canonical_weather(m_data.get("weather")) or "Clear"
        t1 = {"name": m_data["team1"], "players": roster1, "color": t1_data.get("color", "#6B7280")}
        t2 = {"name": m_data["team2"], "players": roster2, "color": t2_data.get("color", "#6B7280")}

        match, _runner = _build_tournament_sim_match(
            tourney, t1, t2, pitch, weather, match_id, ctx.author.id)

        r_label = f"R{m_data['round']}" if isinstance(m_data['round'], int) else m_data['round']
        _fmt_note = " · 5-day Test" if _tm_is_test(match) else ""
        status_msg = await ctx.send(f"⚡ Simulating **Match #{match_id}** ({r_label}){_fmt_note} — {t1['name']} ({src1}) vs {t2['name']} ({src2})…")
        try:
            await asyncio.to_thread(_runner, match)
        except Exception as e:
            return await status_msg.edit(content=f"❌ Simulation failed: {e}")
        # Tests keep scorecard_players None - see the same guard in simulate_all.
        if not _tm_is_test(match):
            try:
                match._scorecard_players = extract_scorecard_players(match)
            except Exception as _e:
                print(f"cvt sim scorecard extract failed M{match_id}: {_e}")
                match._scorecard_players = None

        tc = self.bot.cogs.get("TournamentCog")
        if tc:
            await tc.on_tournament_match_complete(match)
        else:
            self.bot.dispatch("tournament_match_complete", match)
            await asyncio.sleep(0.5)

        tourney = get_server_tournament(server_id)
        _news = tourney.pop("pending_injury_news", []) if tourney else []
        injury_suffix = ""
        if _news:
            save_tournament(tourney)
            injury_suffix = "\n🚑 " + ", ".join(f"**{it['player']}** ({it['team']}, out {it['severity']}m)" for it in _news)
            # Also announce in the injury channel (pings owners), exactly like real matches
            # and simall - the result-message suffix alone doesn't reach that channel.
            team_owners = {t["name"]: t.get("owner_id") for t in tourney.get("teams", [])}
            rep, pings = ["🚑 **Injury Report:**"], []
            for it in _news:
                mw = "match" if it["severity"] == 1 else "matches"
                rep.append(f"• **{it['player']}** ({it['team']}) — out **{it['severity']}** {mw}")
                oid = team_owners.get(it["team"])
                if oid and oid not in pings: pings.append(oid)
            if pings: rep.append(" ".join(f"<@{u}>" for u in pings))
            inj_ch_id = tourney.get("injury_channel_id")
            inj_ch = (self.bot.get_channel(int(inj_ch_id)) if inj_ch_id else None) or ctx.channel
            try:
                await inj_ch.send("\n".join(rep))
            except Exception as _e:
                print(f"cvt sim injury report send failed M{match_id}: {_e}")

        if _tm_is_test(match):
            # Test: both innings per side, and the engine's verdict verbatim. No stored
            # scorecard to point at, so the card hint is dropped.
            return await status_msg.edit(content=(
                f"✅ **Match #{match_id}** ({r_label}) simulated — 5-day Test:\n"
                f"**{t1['name']}** {_test_innings_summary(match, t1['name'])}  vs  "
                f"**{t2['name']}** {_test_innings_summary(match, t2['name'])}\n"
                f"🏆 **{match.result or 'Match Drawn'}**{injury_suffix}"))

        inn1, inn2 = match.innings1, match.innings2
        if inn2.total_runs >= match.target:
            win_str = f"{inn2.batting_team['name']} won by {10 - inn2.wickets} wickets"
        elif inn2.total_runs == match.target - 1:
            win_str = "Match tied" if not getattr(match, "tiebreak_winner_name", None) else f"{match.tiebreak_winner_name} won (Super Over)"
        else:
            win_str = f"{inn1.batting_team['name']} won by {inn1.total_runs - inn2.total_runs} runs"
        await status_msg.edit(content=(
            f"✅ **Match #{match_id}** ({r_label}) simulated:\n"
            f"**{inn1.batting_team['name']}** {inn1.total_runs}/{inn1.wickets} ({inn1.total_balls // 6}.{inn1.total_balls % 6})  vs  "
            f"**{inn2.batting_team['name']}** {inn2.total_runs}/{inn2.wickets} ({inn2.total_balls // 6}.{inn2.total_balls % 6})\n"
            f"🏆 **{win_str}**{injury_suffix}\n"
            f"-# `cvt match_scorecard {match_id}` for the full card"))

    @tournament.command(name="add_manager", help="[MANAGER] Assign a tournament manager.\nUsage: tournament add_manager <@user>")
    async def t_add_manager(self, ctx, user: discord.Member):
        server_id = str(ctx.guild.id)
        tourney = get_server_tournament(server_id)
        is_mgr = (ctx.author.id in OWNER_IDS) or (ctx.author.guild_permissions.administrator) or (tourney and str(ctx.author.id) in tourney.get("managers", []))
        if not tourney: return await ctx.send("❌ No tournament exists.")
        if not is_mgr: return await ctx.send("❌ Managers only.")
        uid = str(user.id)
        if uid not in tourney["managers"]:
            tourney["managers"].append(uid)
            save_tournament(tourney)
        await ctx.send(f"✅ {user.mention} is now a Tournament Manager!")

    @tournament.command(name="remove_team", help="[MANAGER] Remove a team from the tournament.\nUsage: tournament remove_team \"<team_name>\"")
    async def t_remove_team(self, ctx, *, team_name: str):
        server_id = str(ctx.guild.id)
        tourney = get_server_tournament(server_id)
        is_mgr = (ctx.author.id in OWNER_IDS) or (ctx.author.guild_permissions.administrator) or (tourney and str(ctx.author.id) in tourney.get("managers", []))
        if not tourney: return await ctx.send("❌ No tournament exists.")
        if not is_mgr: return await ctx.send("❌ Managers only.")
        if tourney["status"] != "registration": return await ctx.send("❌ Cannot remove teams after tournament has started.")
        team = self._team_by_ref(ctx, tourney, team_name)
        if team is None: return await ctx.send(f"❌ Team **{team_name}** not found (use the team name or ping its @owner).")
        tname = team["name"]
        tourney["teams"].remove(team)
        save_tournament(tourney)
        await ctx.send(f"✅ Team **{tname}** removed.")

    @tournament.command(name="transfer_team", help="[MANAGER] Transfer team ownership to a new user.\nUsage: tournament transfer_team \"<team_name>\" @new_owner")
    async def t_transfer_team(self, ctx, team_name: str, new_owner: discord.Member):
        server_id = str(ctx.guild.id)
        tourney = get_server_tournament(server_id)
        if not tourney:
            return await ctx.send("❌ No tournament exists.")
        is_mgr = (ctx.author.id in OWNER_IDS) or ctx.author.guild_permissions.administrator or (str(ctx.author.id) in tourney.get("managers", []))
        if not is_mgr:
            return await ctx.send("❌ Managers only.")
        team = next((t for t in tourney["teams"] if t["name"].lower() == team_name.lower()), None)
        if not team:
            return await ctx.send(f"❌ Team **{team_name}** not found.")
        if str(new_owner.id) == team.get("owner_id"):
            return await ctx.send(f"❌ {new_owner.mention} already owns **{team['name']}**.")
        old_owner_id = team.get("owner_id")
        team["owner_id"] = str(new_owner.id)
        save_tournament(tourney)
        old_mention = f"<@{old_owner_id}>" if old_owner_id else "*(no previous owner)*"
        await ctx.send(f"✅ **{team['name']}** ownership transferred from {old_mention} → {new_owner.mention}.")

    @tournament.command(name="summary", aliases=["recap", "full_summary", "report"], help="The complete tournament report: overview, standings, knockout results, EVERY leaderboard in detail, and match records. Run it (and pin it!) before deleting a finished tournament.\nUsage: tournament summary")
    async def t_summary(self, ctx):
        server_id = str(ctx.guild.id)
        tourney = get_server_tournament(server_id)
        if not tourney:
            return await ctx.send("❌ No tournament exists in this server.")
        if tourney.get("status") == "registration":
            return await ctx.send("❌ Nothing to report yet — the tournament hasn't started.")
        try:
            embeds = build_tournament_summary_embeds(tourney)
        except Exception as e:
            print(f"tournament summary failed: {e}")
            return await ctx.send(f"❌ Couldn't build the report: {e}")
        for e in embeds:
            await ctx.send(embed=e)
            await asyncio.sleep(0.4)   # gentle pacing - the report is 4-6 embeds

    @tournament.command(name="force_delete", help="[ADMIN] Forcefully delete this server's tournament.\nUsage: tournament force_delete")
    async def t_force_delete(self, ctx):
        if not ctx.author.guild_permissions.administrator and ctx.author.id not in OWNER_IDS:
            return await ctx.send("❌ Server Admins only.")
        server_id = str(ctx.guild.id)
        from core.subscription_manager import DB_CACHE
        before = DB_CACHE.get("tournaments", []) or []
        # Match on str() of both sides so an entry saved with an int server_id still gets cleaned.
        DB_CACHE["tournaments"] = [t for t in before if str(t.get("server_id")) != server_id]
        removed = len(before) - len(DB_CACHE["tournaments"])
        if removed == 0:
            return await ctx.send("❌ No tournament exists for this server.")
        await asyncio.to_thread(save_tournament_data_to_bin)
        await ctx.send(f"🗑️ Tournament deleted ({removed} removed).")

    @tournament.command(name="set_theme", help="[ADMIN] Set the tournament theme - scorecard style, and for ACL/ICA the fixtures, points table and over-hub logo templates too.\nUsage: tournament set_theme <Default|Crimson Cricket|T20 World Cup|ACL|ICA>")
    async def t_set_theme(self, ctx, *, theme_name: str):
        if not ctx.author.guild_permissions.administrator and ctx.author.id not in OWNER_IDS:
            return await ctx.send("❌ Server Admins only.")
        server_id = str(ctx.guild.id)
        tourney = get_server_tournament(server_id)
        if not tourney: return await ctx.send("❌ No tournament exists.")
        # "Default"/"Crimson Cricket"/"T20 World Cup" only restyle the scorecard; the
        # EVENT_THEMES names swap the whole template pack (fixtures, points table,
        # match summary, over-hub logo) onto ANY tournament type.
        valid = ["Default", "Crimson Cricket", "T20 World Cup"] + [v["label"] for v in EVENT_THEMES.values()]
        match_theme = next((v for v in valid if v.lower() == theme_name.lower()), None)
        if not match_theme: return await ctx.send(f"❌ Invalid theme. Options: {', '.join(valid)}")
        tourney["theme"] = match_theme
        save_tournament(tourney)
        _pack = event_theme_key(match_theme)
        _extra = " — fixtures, points table, match summary and the over-hub logo now use this pack." if _pack else ""
        await ctx.send(f"✅ Theme set to `{match_theme}`.{_extra}")

    @tournament.command(name="set_home_pitch", aliases=["sethome", "home_pitch"], help="[MANAGER] Set a team's home pitch (used by Home-Pitch conditions mode).\nUsage: tournament set_home_pitch \"<team>\" <pitch>")
    async def t_set_home_pitch(self, ctx, team_name: str, *, pitch: str):
        server_id = str(ctx.guild.id)
        tourney = get_server_tournament(server_id)
        if not tourney: return await ctx.send("❌ No tournament exists.")
        is_mgr = (ctx.author.id in OWNER_IDS) or ctx.author.guild_permissions.administrator or (str(ctx.author.id) in tourney.get("managers", []))
        if not is_mgr: return await ctx.send("❌ Managers only.")
        team = self._team_by_ref(ctx, tourney, team_name)
        if not team: return await ctx.send(f"❌ No team **{team_name}** in this tournament (use the team name or ping its @owner).")
        cp = canonical_pitch(pitch)
        if not cp: return await ctx.send(f"❌ Invalid pitch **{pitch}**.\nOptions: {', '.join(ALL_PITCHES)}")
        team["home_pitch"] = cp
        save_tournament(tourney)
        await ctx.send(f"🏟️ **{team['name']}** home pitch set to **{cp}**.")

    @tournament.command(name="set_conditions", aliases=["setcond", "conditions"], help="[MANAGER] Override a pending match's pitch/weather.\nUsage: tournament set_conditions <match_id> <pitch> [weather]")
    async def t_set_conditions(self, ctx, match_id: int, pitch: str, *, weather: str = None):
        server_id = str(ctx.guild.id)
        tourney = get_server_tournament(server_id)
        if not tourney: return await ctx.send("❌ No tournament exists.")
        is_mgr = (ctx.author.id in OWNER_IDS) or ctx.author.guild_permissions.administrator or (str(ctx.author.id) in tourney.get("managers", []))
        if not is_mgr: return await ctx.send("❌ Managers only.")
        m = next((x for x in tourney.get("schedule", []) if x["match_id"] == match_id), None)
        if not m: return await ctx.send(f"❌ No match **#{match_id}** in this tournament.")
        if m.get("status") == "completed": return await ctx.send(f"❌ Match #{match_id} is already completed.")
        cp = canonical_pitch(pitch)
        if not cp: return await ctx.send(f"❌ Invalid pitch **{pitch}**.\nOptions: {', '.join(ALL_PITCHES)}")
        m["pitch"] = cp
        if weather:
            cw = canonical_weather(weather)
            if not cw: return await ctx.send(f"❌ Invalid weather **{weather}**.\nOptions: {', '.join(ALL_WEATHER)}")
            m["weather"] = cw
        elif not m.get("weather"):
            m["weather"] = "Clear"
        save_tournament(tourney)
        await ctx.send(f"🛠️ Match **#{match_id}** ({m['team1']} vs {m['team2']}) → 🏟️ **{m['pitch']}** · 🌤️ **{m.get('weather', 'Clear')}**")

    @tournament.command(name="homepitch", aliases=["homepitches", "home_pitches"], help="List each team's home pitch.\nUsage: tournament homepitch")
    async def t_homepitch(self, ctx):
        server_id = str(ctx.guild.id)
        tourney = get_server_tournament(server_id)
        if not tourney: return await ctx.send("❌ No tournament exists.")
        teams = tourney.get("teams", [])
        if not teams: return await ctx.send("📋 No teams yet.")
        mode = tourney.get("conditions_mode", "manual")
        lines = []
        for t in sorted(teams, key=lambda x: x["name"].lower()):
            cp = canonical_pitch(t.get("home_pitch"))
            lines.append(f"• **{t['name']}** — {('🏟️ ' + cp) if cp else '❌ *not set*'}")
        set_n = sum(1 for t in teams if canonical_pitch(t.get("home_pitch")))
        e = discord.Embed(title=f"🏟️ {tourney['name']} — Home Pitches",
                          description="\n".join(lines), color=discord.Color.green())
        foot = f"{set_n}/{len(teams)} set"
        foot += " · all required before `cvt start`" if mode == "home" else f" · conditions mode: {mode} (home pitch used only in 'home' mode)"
        e.set_footer(text=foot)
        await ctx.send(embed=e)

    # Stadiums (cosmetic ACL venue labels)
    @tournament.command(name="stadiums", aliases=["venues", "stadium_list", "stadium"], help="List the stadium pool.\nUsage: tournament stadiums")
    async def t_stadiums(self, ctx, *, name: str = None):
        server_id = str(ctx.guild.id)
        tourney = get_server_tournament(server_id)
        if not tourney: return await ctx.send("❌ No tournament exists.")
        if name:
            return await ctx.send("🏟️ Stadiums are cosmetic labels — there are no per-venue stats.")
        from league.stadium_manager import linked_stadiums
        if linked_stadiums(tourney):
            # Linked mode: the "pool" is the teams' home grounds - show those.
            return await self.t_home_stadiums.callback(self, ctx)
        pool = get_stadium_pool(tourney)
        sched = tourney.get("schedule", [])
        counts = {}
        for m in sched:
            s = m.get("stadium")
            if s: counts[s] = counts.get(s, 0) + 1
        assigned = sum(counts.values())
        e = discord.Embed(title=f"🏟️ {tourney['name']} — Stadiums",
                          color=discord.Color.from_rgb(200, 30, 40))
        if pool:
            lines = []
            for i, s in enumerate(pool):
                c = counts.get(s, 0)
                tail = f"  · {c} fixture{'s' if c != 1 else ''}" if c else ""
                lines.append(f"`{i+1:>2}` 📍 **{s}**{tail}")
            e.description = "\n".join(lines)
        else:
            e.description = "*No stadiums in the pool.* Add some with `cvt stadium_add \"<name>\"`."
        foot = f"{len(pool)} venue(s)"
        if sched: foot += f" · {assigned}/{len(sched)} fixtures assigned"
        foot += " · cosmetic only (pitch & weather are separate)"
        e.set_footer(text=foot)
        await ctx.send(embed=e)

    @tournament.command(name="stadium_add", aliases=["addstadium", "add_stadium"], help="[MANAGER] Add a stadium to the tournament's venue pool.\nUsage: tournament stadium_add \"<name>\"")
    async def t_stadium_add(self, ctx, *, name: str):
        server_id = str(ctx.guild.id)
        tourney = get_server_tournament(server_id)
        if not tourney: return await ctx.send("❌ No tournament exists.")
        is_mgr = (ctx.author.id in OWNER_IDS) or ctx.author.guild_permissions.administrator or (str(ctx.author.id) in tourney.get("managers", []))
        if not is_mgr: return await ctx.send("❌ Managers only.")
        nm = name.strip().strip('"').strip()
        if not nm: return await ctx.send("❌ Provide a stadium name.")
        pool = tourney.setdefault("stadiums", [])
        if canonical_stadium(nm, pool):
            return await ctx.send(f"⚠️ **{nm}** is already in the pool.")
        pool.append(nm)
        tourney.pop("stadiums_cleared", None)   # the pool is deliberate again
        save_tournament(tourney)
        await ctx.send(f"🏟️ Added 📍 **{nm}** to the stadium pool ({len(pool)} total).")

    @tournament.command(name="stadium_remove", aliases=["removestadium", "remove_stadium", "delstadium"], help="[MANAGER] Remove a stadium from the tournament's venue pool.\nUsage: tournament stadium_remove \"<name>\"")
    async def t_stadium_remove(self, ctx, *, name: str):
        server_id = str(ctx.guild.id)
        tourney = get_server_tournament(server_id)
        if not tourney: return await ctx.send("❌ No tournament exists.")
        is_mgr = (ctx.author.id in OWNER_IDS) or ctx.author.guild_permissions.administrator or (str(ctx.author.id) in tourney.get("managers", []))
        if not is_mgr: return await ctx.send("❌ Managers only.")
        pool = tourney.get("stadiums", [])
        cs = canonical_stadium(name, pool)
        if not cs: return await ctx.send(f"❌ **{name.strip()}** isn't in the pool. `cvt stadiums` to view.")
        pool.remove(cs)
        if not pool:
            tourney["stadiums_cleared"] = True   # empty on purpose - don't reseed defaults
        save_tournament(tourney)
        await ctx.send(f"🗑️ Removed **{cs}** from the pool ({len(pool)} left). *Matches already on it keep the label — re-roll or `cvt set_stadium` to change.*")

    @tournament.command(name="stadium_clear", aliases=["clearstadiums", "clear_stadiums"], help="[MANAGER] Clear the entire stadium pool (fixtures then show no venue).\nUsage: tournament stadium_clear")
    async def t_stadium_clear(self, ctx):
        server_id = str(ctx.guild.id)
        tourney = get_server_tournament(server_id)
        if not tourney: return await ctx.send("❌ No tournament exists.")
        is_mgr = (ctx.author.id in OWNER_IDS) or ctx.author.guild_permissions.administrator or (str(ctx.author.id) in tourney.get("managers", []))
        if not is_mgr: return await ctx.send("❌ Managers only.")
        tourney["stadiums"] = []
        tourney["stadiums_cleared"] = True   # don't reseed the defaults behind their back
        save_tournament(tourney)
        await ctx.send("🧹 Stadium pool cleared — fixtures will show no venue. Add new ones with `cvt stadium_add \"<name>\"`.")

    @tournament.command(name="reroll_stadiums", aliases=["stadium_reroll", "reroll_venues"], help="[MANAGER] Randomly reassign stadiums to all upcoming matches from the pool.\nUsage: tournament reroll_stadiums")
    async def t_reroll_stadiums(self, ctx):
        server_id = str(ctx.guild.id)
        tourney = get_server_tournament(server_id)
        if not tourney: return await ctx.send("❌ No tournament exists.")
        is_mgr = (ctx.author.id in OWNER_IDS) or ctx.author.guild_permissions.administrator or (str(ctx.author.id) in tourney.get("managers", []))
        if not is_mgr: return await ctx.send("❌ Managers only.")
        from league.stadium_manager import linked_stadiums
        if linked_stadiums(tourney):
            return await ctx.send("🔒 Matches are played at the **home team's ground** — venues can't be rerolled.")
        pool = get_stadium_pool(tourney)
        if not pool: return await ctx.send("❌ The stadium pool is empty. Add venues with `cvt stadium_add` first.")
        n = reroll_stadiums(tourney)
        save_tournament(tourney)
        await ctx.send(f"🎲 Reassigned stadiums to **{n}** upcoming match(es) from {len(pool)} venue(s).")

    @tournament.command(name="set_stadium", aliases=["setstadium", "set_venue", "venue"], help="[MANAGER] Set/override a match's stadium (cosmetic).\nUsage: tournament set_stadium <match_id> <name | none>")
    async def t_set_stadium(self, ctx, match_id: int, *, name: str):
        server_id = str(ctx.guild.id)
        tourney = get_server_tournament(server_id)
        if not tourney: return await ctx.send("❌ No tournament exists.")
        is_mgr = (ctx.author.id in OWNER_IDS) or ctx.author.guild_permissions.administrator or (str(ctx.author.id) in tourney.get("managers", []))
        if not is_mgr: return await ctx.send("❌ Managers only.")
        m = next((x for x in tourney.get("schedule", []) if x["match_id"] == match_id), None)
        if not m: return await ctx.send(f"❌ No match **#{match_id}** in this tournament.")
        if m.get("status") == "completed": return await ctx.send(f"❌ Match #{match_id} is already completed.")
        nm = name.strip().strip('"').strip()
        if nm.lower() in ("none", "clear", "remove", "-"):
            m.pop("stadium", None)
            save_tournament(tourney)
            return await ctx.send(f"🏟️ Cleared the stadium for match **#{match_id}**.")
        pool = tourney.get("stadiums", [])
        match_name = canonical_stadium(nm, pool)
        m["stadium"] = match_name or nm
        note = "" if match_name else " *(not in pool — set as a one-off; `cvt stadium_add` to add it)*"
        save_tournament(tourney)
        await ctx.send(f"🏟️ Match **#{match_id}** ({m['team1']} vs {m['team2']}) → 📍 **{m['stadium']}**{note}")

    @tournament.command(name="set_home_stadium", aliases=["sethomestadium", "home_stadium", "shs"], help="[MANAGER/OWNER] Set a team's home ground (linked-stadium tournaments).\nUsage: tournament set_home_stadium \"<team>\" <stadium name> <pitch>")
    async def t_set_home_stadium(self, ctx, team_name: str, *, venue: str):
        server_id = str(ctx.guild.id)
        tourney = get_server_tournament(server_id)
        if not tourney: return await ctx.send("❌ No tournament exists.")
        from league.stadium_manager import linked_stadiums
        if not linked_stadiums(tourney):
            return await ctx.send("❌ Home stadiums need a tournament created with **stadiums=linked**.")
        if tourney["status"] != "registration":
            return await ctx.send("❌ Home grounds are locked once the tournament starts.")
        team = self._team_by_ref(ctx, tourney, team_name)
        if not team: return await ctx.send(f"❌ No team **{team_name}** in this tournament (use the team name or ping its @owner).")
        is_mgr = (ctx.author.id in OWNER_IDS) or ctx.author.guild_permissions.administrator or (str(ctx.author.id) in tourney.get("managers", []))
        if not is_mgr and team.get("owner_id") != str(ctx.author.id):
            return await ctx.send("❌ Only Managers or the Team Owner can set the home stadium.")

        # Linked mode: free-form stadium name, LAST word must be the fixed home pitch.
        parts = venue.strip().strip('"').rsplit(None, 1)
        if len(parts) < 2:
            return await ctx.send("❌ Linked stadiums need a name **and** a pitch: `cvt set_home_stadium \"<team>\" <stadium name> <pitch>`\n"
                                  f"Pitches: {', '.join(ALL_PITCHES)}")
        stadium_name, pitch_raw = parts[0].strip().strip('"'), parts[1]
        cp = canonical_pitch(pitch_raw)
        if not cp:
            return await ctx.send(f"❌ Invalid pitch **{pitch_raw}** (the LAST word must be the pitch).\nOptions: {', '.join(ALL_PITCHES)}")
        if not stadium_name:
            return await ctx.send("❌ Provide a stadium name before the pitch.")
        team["home_stadium"] = stadium_name
        team["home_pitch"] = cp   # the linked ground CARRIES the fixed pitch (home-conditions machinery)
        save_tournament(tourney)
        await ctx.send(f"🏟️ **{team['name']}** will play their home games at **{stadium_name}** — a fixed **{cp}** pitch.")

    @tournament.command(name="home_stadiums", aliases=["homestadiums", "venues_home", "hs"], help="List each team's home ground and its pitch (linked-stadium tournaments).\nUsage: tournament home_stadiums")
    async def t_home_stadiums(self, ctx):
        server_id = str(ctx.guild.id)
        tourney = get_server_tournament(server_id)
        if not tourney: return await ctx.send("❌ No tournament exists.")
        from league.stadium_manager import linked_stadiums
        if not linked_stadiums(tourney):
            return await ctx.send("❌ Home stadiums need a tournament created with **stadiums=linked**.")
        teams = tourney.get("teams", [])
        if not teams: return await ctx.send("📋 No teams yet.")
        lines = []
        for t in sorted(teams, key=lambda x: x["name"].lower()):
            v = t.get("home_stadium")
            pitch = canonical_pitch(t.get("home_pitch"))
            if v and pitch:
                lines.append(f"• **{t['name']}** — 📍 {v} *({pitch} pitch)*")
            else:
                lines.append(f"• **{t['name']}** — ❌ *not set*")
        set_n = sum(1 for ln in lines if "❌" not in ln)
        e = discord.Embed(title=f"🏟️ {tourney['name']} — Home Grounds",
                          description="\n".join(lines), color=discord.Color.from_rgb(20, 60, 160))
        e.set_footer(text=f"{set_n}/{len(teams)} set · all required before cvt start")
        await ctx.send(embed=e)

    # Default XI
    @tournament.command(name="set_default_xi", aliases=["sdxi", "set_default11", "setdefaultxi"], help="[OWNER/MANAGER] Save your team's default XI (paste 11 names; order = batting order; '(C)' marks captain; impact tournaments: lines 12-16 = Impact Subs; 'clear' removes).\nUsage: tournament set_default_xi [team]")
    async def t_set_default_xi(self, ctx, *, team_name: str = None):
        server_id = str(ctx.guild.id)
        tourney = get_server_tournament(server_id)
        if not tourney: return await ctx.send("❌ No tournament exists.")
        is_mgr = (ctx.author.id in OWNER_IDS) or ctx.author.guild_permissions.administrator or (str(ctx.author.id) in tourney.get("managers", []))
        if team_name:
            team = self._team_by_ref(ctx, tourney, team_name)
            if not team: return await ctx.send(f"❌ Team **{team_name}** not found.")
            if not is_mgr and team.get("owner_id") != str(ctx.author.id):
                return await ctx.send("❌ Only Managers can set another team's default XI.")
        else:
            team = next((t for t in tourney["teams"] if t.get("owner_id") == str(ctx.author.id)), None)
            if not team: return await ctx.send("❌ You don't own a team here. Managers: `cvt set_default_xi <team>`.")
        squad = team.get("squad", [])
        if len(squad) < 11:
            return await ctx.send(f"❌ **{team['name']}** hasn't submitted a squad yet.")

        impact_on = bool(tourney.get("impact_player", False))
        impact_hint = (" You can add up to **5 Impact Subs** on lines 12-16 — they'll auto-apply with the default XI."
                       if impact_on else "")
        await ctx.send(f"📋 Paste the **default XI for {team['name']}** — 11 names, one per line "
                       f"(order = batting order, `(C)` after a name marks the captain, `L` marks a "
                       f"no-bowl player).{impact_hint} "
                       f"Type `clear` to remove the saved default. *3 minutes.*")
        def check(m): return m.author.id == ctx.author.id and m.channel.id == ctx.channel.id
        try:
            msg = await self.bot.wait_for("message", timeout=180.0, check=check)
        except asyncio.TimeoutError:
            return await ctx.send("⏳ Timed out — run `cvt set_default_xi` again.")
        if msg.content.strip().lower() == "clear":
            team.pop("default_xi", None); team.pop("default_captain", None)
            team.pop("default_impact", None); team.pop("default_nobowl", None)
            save_tournament(tourney)
            return await msg.reply(f"🧹 Default XI cleared for **{team['name']}**.")

        max_lines = 16 if impact_on else 13
        found, missing, cap_name, cap_err, _low = parse_pasted_roster(msg.content, squad, max_lines=max_lines)
        xi, subs = found[:11], found[11:]
        errs = []
        if missing: errs.append("Not in the squad: " + ", ".join(f"**{n}**" for n in missing[:6]))
        if len(found) < 11: errs.append(f"Need at least **11** — found **{len(found)}**.")
        if not impact_on and len(found) > 11:
            errs.append(f"This tournament has **no Impact Player rule** — paste exactly 11 (found {len(found)}).")
        if cap_err == "multiple": errs.append("Multiple `(C)` markers — mark exactly one captain (or none).")
        if cap_name and len(found) >= 11 and cap_name not in {p["name"] for p in xi}:
            errs.append(f"Captain **{cap_name}** is in the impact subs — the `(C)` must be on one of the first 11.")
        if len(xi) == 11 and not _has_wk(xi): errs.append("No **Wicket-Keeper** in the XI — include a `WK`-role player.")
        if errs:
            return await msg.reply("❌ **Invalid XI:**\n• " + "\n• ".join(errs) + "\n*Run `cvt set_default_xi` again.*")

        team["default_xi"] = [p["name"] for p in xi]
        if impact_on and subs:
            team["default_impact"] = [p["name"] for p in subs]
        else:
            team.pop("default_impact", None)
        # Persist the no-bowl 'L' tags (XI + any saved subs) so both real matches and sims
        # re-apply them - resolve_default_xi / resolve_default_subs look this list up.
        _nobowl = [p["name"] for p in found if p.get("avoid_bowl")]
        if _nobowl:
            team["default_nobowl"] = _nobowl
        else:
            team.pop("default_nobowl", None)
        if cap_name: team["default_captain"] = cap_name
        else: team.pop("default_captain", None)
        save_tournament(tourney)
        cap_note = f"\n🧢 Captain: **{cap_name}**" if cap_name else ""
        sub_note = ("\n🔄 Impact Subs: " + ", ".join(f"**{p['name']}**" for p in subs)) if (impact_on and subs) else ""
        await msg.reply(f"✅ **Default XI saved for {team['name']}** — offered at every match start and used by sims:\n"
                        + format_xi_display(xi) + cap_note + sub_note +
                        "\n-# invalid automatically if a member is injured or leaves the squad")

    @tournament.command(name="default_xi", aliases=["dxi", "defaultxi"], help="View a team's saved default XI.\nUsage: tournament default_xi [team]")
    async def t_default_xi(self, ctx, *, team_name: str = None):
        server_id = str(ctx.guild.id)
        tourney = get_server_tournament(server_id)
        if not tourney: return await ctx.send("❌ No tournament exists.")
        if team_name:
            team = self._team_by_ref(ctx, tourney, team_name)
            if not team: return await ctx.send(f"❌ Team **{team_name}** not found.")
        else:
            team = next((t for t in tourney["teams"] if t.get("owner_id") == str(ctx.author.id)), None)
            if not team: return await ctx.send("❌ You don't own a team here — specify one: `cvt default_xi <team>`.")
        names = team.get("default_xi")
        if not names:
            return await ctx.send(f"ℹ️ **{team['name']}** has no default XI saved. `cvt set_default_xi` to save one.")
        by_name = {p["name"].lower(): p for p in team.get("squad", [])}
        nobowl = {n.lower() for n in team.get("default_nobowl", [])}
        lines = []
        for i, nm in enumerate(names, 1):
            p = by_name.get(nm.lower())
            l_mark = " · 🚫L" if nm.lower() in nobowl else ""
            if p is None:
                lines.append(f"`{i:>2}.` ~~{nm}~~ ❌ *no longer in squad*")
            elif p.get("injured"):
                lines.append(f"`{i:>2}.` **{nm}** 🚑 *injured*{l_mark}")
            else:
                lines.append(f"`{i:>2}.` **{nm}**{l_mark}")
        fit = resolve_default_xi(team, [p for p in team.get("squad", []) if not p.get("injured")])
        status = "🟢 valid — will be offered at match start" if fit else "🔴 currently INVALID (injury/missing player) — the match will ask for a typed XI"
        cap = team.get("default_captain")
        desc = "\n".join(lines) + (f"\n🧢 Captain: **{cap}**" if cap else "")
        imp_names = team.get("default_impact") or []
        if imp_names:
            imp_lines = []
            for nm in imp_names:
                p = by_name.get(nm.lower())
                if p is None: imp_lines.append(f"~~{nm}~~ ❌")
                elif p.get("injured"): imp_lines.append(f"{nm} 🚑")
                else: imp_lines.append(nm)
            desc += "\n🔄 Impact Subs: " + ", ".join(imp_lines)
        e = discord.Embed(title=f"📋 {team['name']} — Default XI",
                          description=desc,
                          color=discord.Color.green() if fit else discord.Color.red())
        e.set_footer(text=status)
        await ctx.send(embed=e)

    @tournament.command(name="duplicates", aliases=["dupes", "duplicate_players", "check_duplicates"], help="List any player who appears in more than one team's squad.\nUsage: tournament duplicates")
    async def t_duplicates(self, ctx):
        server_id = str(ctx.guild.id)
        tourney = get_server_tournament(server_id)
        if not tourney: return await ctx.send("❌ No tournament exists.")
        teams = tourney.get("teams", [])
        if not teams: return await ctx.send("📋 No teams registered yet.")

        # Map each player (case-insensitive) to the list of teams that claim him.
        owners = {}
        for t in teams:
            for p in t.get("squad", []):
                key = p["name"].strip().lower()
                entry = owners.setdefault(key, {"name": p["name"], "teams": []})
                if t["name"] not in entry["teams"]:
                    entry["teams"].append(t["name"])

        dupes = sorted((e for e in owners.values() if len(e["teams"]) > 1),
                       key=lambda e: (-len(e["teams"]), e["name"].lower()))
        submitted = sum(1 for t in teams if t.get("squad"))
        if not dupes:
            return await ctx.send(f"✅ **No duplicate players** — every player across the {submitted} submitted squad(s) is in exactly one team.")

        lines = [f"• **{e['name']}** ({len(e['teams'])} teams): "
                 + " · ".join(f"**{tm}**" for tm in e["teams"]) for e in dupes]
        e = discord.Embed(
            title=f"⚠️ {tourney['name']} — Duplicate Players ({len(dupes)})",
            description="These players appear in more than one squad — fix with `cvt replace_player` before starting:",
            color=discord.Color.red())
        # chunk to respect Discord's 1024-char field limit
        chunk, cur, first = [], 0, True
        for ln in lines:
            if cur + len(ln) + 1 > 1000 and chunk:
                e.add_field(name="Duplicates" if first else "​", value="\n".join(chunk), inline=False)
                chunk, cur, first = [], 0, False
            chunk.append(ln); cur += len(ln) + 1
        if chunk:
            e.add_field(name="Duplicates" if first else "​", value="\n".join(chunk), inline=False)
        e.set_footer(text=f"{len(dupes)} duplicated player(s) across {submitted} submitted squad(s)")
        await ctx.send(embed=e)

    @tournament.command(name="fill_squads", aliases=["fillsquads", "autofill_squads"], help="[MANAGER] Auto-fill under-min squads with unpicked players below a rating cap.\nUsage: tournament fill_squads <max_rating>")
    async def t_fill_squads(self, ctx, cap: float):
        server_id = str(ctx.guild.id)
        tourney = get_server_tournament(server_id)
        if not tourney: return await ctx.send("❌ No tournament exists.")
        is_mgr = (ctx.author.id in OWNER_IDS) or ctx.author.guild_permissions.administrator or (str(ctx.author.id) in tourney.get("managers", []))
        if not is_mgr: return await ctx.send("❌ Managers only.")
        if tourney["status"] != "registration":
            return await ctx.send("❌ Squads can only be auto-filled before the tournament starts.")
        min_s = tourney.get("min_squad", 11)
        under = [t for t in tourney["teams"] if len(t.get("squad", [])) < min_s]
        if not under:
            return await ctx.send(f"✅ Every team already meets the minimum squad size ({min_s}).")

        taken = {p["name"].lower() for t in tourney["teams"] for p in t.get("squad", [])}
        pool = [p for p in get_all_players()
                if p["name"].lower() not in taken and _player_overall(p) < cap]
        random.shuffle(pool)
        need_total = sum(min_s - len(t.get("squad", [])) for t in under)
        if not pool:
            return await ctx.send(f"❌ No unpicked players below rating **{cap:g}** available.")

        # Deal round-robin (one player per team per pass) so no team hogs the pool.
        plan = {t["name"]: [] for t in under}
        idx = 0
        while idx < len(pool) and any(len(t.get("squad", [])) + len(plan[t["name"]]) < min_s for t in under):
            for t in under:
                if idx >= len(pool): break
                if len(t.get("squad", [])) + len(plan[t["name"]]) < min_s:
                    plan[t["name"]].append(pool[idx]); idx += 1

        # Keep the plan under Discord's 2000-char message limit (this text is reused in the
        # confirm prompt and the completion edit): list names if they fit, else fall back to
        # per-team counts, else trim with an "…and N more".
        items = [(tn, ps) for tn, ps in plan.items() if ps]
        summary = "\n".join(f"• **{tn}** +{len(ps)}: " + ", ".join(p["name"] for p in ps)
                            for tn, ps in items)
        if len(summary) > 1700:
            lines, used = [], 0
            for i, (tn, ps) in enumerate(items):
                ln = f"• **{tn}** +{len(ps)}"
                if used + len(ln) + 1 > 1700:
                    lines.append(f"…and **{len(items) - i}** more team(s)")
                    break
                lines.append(ln); used += len(ln) + 1
            summary = "\n".join(lines)
        short = "" if idx >= need_total or all(len(t.get("squad", [])) + len(plan[t["name"]]) >= min_s for t in under) \
            else f"\n⚠️ Pool ran out — **{need_total - idx}** slot(s) stay unfilled (raise the cap and re-run)."
        view = SquadConfirmView(ctx.author.id)
        prompt = await ctx.send(f"🧾 **Auto-fill plan** (players with rating < **{cap:g}**, unpicked by any team):\n{summary}{short}\n\nApply?", view=view)
        await view.wait()
        if not view.value:
            return await prompt.edit(content="❌ Auto-fill cancelled — squads untouched.", view=None)
        for t in under:
            t["squad"].extend(plan[t["name"]])
        save_tournament(tourney)
        filled = sum(len(ps) for ps in plan.values())
        await prompt.edit(content=f"✅ **Auto-fill complete** — added **{filled}** player(s):\n{summary}{short}", view=None)

    @tournament.command(name="set_team_color", help="[MANAGER/OWNER] Set a team's scorecard color.\nUsage: tournament set_team_color \"<team_name>\" #RRGGBB")
    async def t_set_team_color(self, ctx, team_name: str, color: str):
        import re as _re
        server_id = str(ctx.guild.id)
        tourney = get_server_tournament(server_id)
        if not tourney: return await ctx.send("❌ No tournament exists.")
        team = self._team_by_ref(ctx, tourney, team_name)
        if not team: return await ctx.send(f"❌ Team **{team_name}** not found (use the team name or ping its @owner).")
        is_mgr = (ctx.author.id in OWNER_IDS) or (ctx.author.guild_permissions.administrator) or (str(ctx.author.id) in tourney.get("managers", []))
        if not is_mgr and team.get("owner_id") != str(ctx.author.id):
            return await ctx.send("❌ Only Managers or the Team Owner can set the colour.")
        if not _re.match(r'^#[0-9A-Fa-f]{6}$', color):
            return await ctx.send("❌ Invalid color format. Use a 6-digit hex code like `#FF0000`.")
        team["color"] = color.upper()
        save_tournament(tourney)
        await ctx.send(embed=discord.Embed(description=f"✅ **{team['name']}** color set to `{color.upper()}`.", color=int(color.lstrip('#'), 16)))

    @tournament.command(name="rename_team", aliases=["team_rename", "renameteam"],
                        help="[MANAGER/OWNER] Rename a team — updates every fixture, result, and stat table to match.\nUsage: tournament rename_team \"<old_name>\" \"<new_name>\"")
    async def t_rename_team(self, ctx, team_name: str, *, new_name: str):
        server_id = str(ctx.guild.id)
        tourney = get_server_tournament(server_id)
        if not tourney: return await ctx.send("❌ No tournament exists.")
        team = self._team_by_ref(ctx, tourney, team_name)
        if not team: return await ctx.send(f"❌ Team **{team_name}** not found (use the team name or ping its @owner).")
        is_mgr = (ctx.author.id in OWNER_IDS) or (ctx.author.guild_permissions.administrator) or (str(ctx.author.id) in tourney.get("managers", []))
        if not is_mgr and team.get("owner_id") != str(ctx.author.id):
            return await ctx.send("❌ Only Managers or the Team Owner can rename this team.")
        if team.get("goat"):
            return await ctx.send("❌ GOAT XIs are fixed event teams and can't be renamed.")
        new_name = new_name.strip().strip('"').strip("'").strip()
        ok, msg = rename_team(tourney, team["name"], new_name)
        await ctx.send(msg)

    @tournament.command(name="set_team_logo", help="[MANAGER/OWNER] Set a team's logo.\nUsage: cvt set_team_logo <standings|match> \"<team_name>\" <emoji_or_url>  (or attach an image)")
    async def t_set_team_logo(self, ctx, logo_type: str, team_name: str, *, value: str = None):
        server_id = str(ctx.guild.id)
        tourney = get_server_tournament(server_id)
        if not tourney:
            return await ctx.send("❌ No tournament exists.")
        if logo_type not in ("standings", "match"):
            return await ctx.send("❌ First argument must be `standings` or `match`.\nUsage: `cvt set_team_logo <standings|match> \"<team_name>\" <emoji_or_url>`")
        team = self._team_by_ref(ctx, tourney, team_name)
        if not team:
            return await ctx.send(f"❌ Team **{team_name}** not found (use the team name or ping its @owner).")
        is_mgr = (ctx.author.id in OWNER_IDS) or ctx.author.guild_permissions.administrator or (str(ctx.author.id) in tourney.get("managers", []))
        if not is_mgr and team.get("owner_id") != str(ctx.author.id):
            return await ctx.send("❌ Only Managers or the Team Owner can set the logo.")

        field = "logo_standings" if logo_type == "standings" else "logo_match"
        label = "Standings" if logo_type == "standings" else "Match"
        where = "points table & bracket" if logo_type == "standings" else "scorecards & match start banner"

        if ctx.message.attachments:
            att = ctx.message.attachments[0]
            if not (att.content_type and att.content_type.startswith("image/")):
                return await ctx.send("❌ Attachment must be an image file.")
            try:
                img_bytes = await att.read()
                # Compressed to a small fixed size - an un-resized upload stored raw
                # is how a tournament with many teams (e.g. TBECS) blows Mongo's 16MB
                # document cap on a LATER, unrelated save.
                team[field] = await run_render(compress_logo_bytes, img_bytes)
            except Exception:
                team[field] = att.url
            save_tournament(tourney)
            return await ctx.send(f"✅ {label} logo for **{team['name']}** set from uploaded image — used in {where}.")
        if not value:
            return await ctx.send("❌ Provide an emoji, a URL, or attach an image.")
        import re as _re
        raw = value.strip()
        if raw.startswith("http://") or raw.startswith("https://"):
            team[field] = raw
            save_tournament(tourney)
            return await ctx.send(f"✅ {label} logo for **{team['name']}** set from URL — used in {where}.")
        if not _re.match(r'<a?:\w+:\d+>', raw):
            ge = discord.utils.get(ctx.guild.emojis, name=raw.strip(':'))
            if ge:
                raw = str(ge)
        team[field] = raw
        save_tournament(tourney)
        await ctx.send(f"✅ {label} logo for **{team['name']}** set to {raw} — used in {where}.")

    @tournament.command(name="set_scoreboard_logo", aliases=["scoreboard_logo", "set_logo", "center_logo"], help="[MANAGER] Set the centre logo on the default scoreboard.\nUsage: cvt set_scoreboard_logo custom <emoji_or_url>  (or attach an image)\n       cvt set_scoreboard_logo default   (revert to the CricVerse logo)")
    async def t_set_scoreboard_logo(self, ctx, mode: str = "custom", *, value: str = None):
        server_id = str(ctx.guild.id)
        tourney = get_server_tournament(server_id)
        if not tourney:
            return await ctx.send("❌ No tournament exists.")
        is_mgr = (ctx.author.id in OWNER_IDS) or ctx.author.guild_permissions.administrator or (str(ctx.author.id) in tourney.get("managers", []))
        if not is_mgr:
            return await ctx.send("❌ Managers only.")

        mode = (mode or "custom").lower()
        if mode in ("default", "reset", "clear", "remove", "cricverse", "none", "off"):
            tourney.pop("scoreboard_logo", None)
            save_tournament(tourney)
            return await ctx.send("✅ Scoreboard centre logo reset to the **default CricVerse logo**.")
        if mode != "custom":
            return await ctx.send("❌ First argument must be `custom` or `default`.\nUsage: `cvt set_scoreboard_logo custom <emoji_or_url>` (or attach an image) · `cvt set_scoreboard_logo default`")

        if ctx.message.attachments:
            att = ctx.message.attachments[0]
            if not (att.content_type and att.content_type.startswith("image/")):
                return await ctx.send("❌ Attachment must be an image file.")
            try:
                img_bytes = await att.read()
                tourney["scoreboard_logo"] = await run_render(compress_logo_bytes, img_bytes)
            except Exception:
                tourney["scoreboard_logo"] = att.url
            save_tournament(tourney)
            return await ctx.send("✅ Custom scoreboard centre logo set from uploaded image.")
        if not value:
            return await ctx.send("❌ Provide an emoji, a URL, or attach an image — or use `cvt set_scoreboard_logo default` to revert.")
        import re as _re
        raw = value.strip()
        if raw.startswith("http://") or raw.startswith("https://"):
            tourney["scoreboard_logo"] = raw
        else:
            if not _re.match(r'<a?:\w+:\d+>', raw):
                ge = discord.utils.get(ctx.guild.emojis, name=raw.strip(':'))
                if ge:
                    raw = str(ge)
            tourney["scoreboard_logo"] = raw
        save_tournament(tourney)
        await ctx.send(f"✅ Custom scoreboard centre logo set to {raw}.")

    @tournament.command(name="set_injury_channel", help="[MANAGER] Set this channel as the injury report channel.\nUsage: tournament set_injury_channel")
    async def t_set_injury_channel(self, ctx):
        server_id = str(ctx.guild.id)
        tourney = get_server_tournament(server_id)
        if not tourney: return await ctx.send("❌ No tournament exists.")
        is_mgr = (ctx.author.id in OWNER_IDS) or ctx.author.guild_permissions.administrator or (str(ctx.author.id) in tourney.get("managers", []))
        if not is_mgr: return await ctx.send("❌ Managers only.")
        tourney["injury_channel_id"] = str(ctx.channel.id)
        save_tournament(tourney)
        await ctx.send(f"✅ Injury reports will now be posted in {ctx.channel.mention}.")

    @tournament.command(name="set_log_channel", aliases=["setlog", "log_channel"], help="[MANAGER] Set this channel as the tournament audit-log channel (logs every tournament-changing command: squad edits, pitch/stadium/theme/colour/logo changes, injuries, results, etc.).\nUsage: tournament set_log_channel [off]")
    async def t_set_log_channel(self, ctx, mode: str = None):
        server_id = str(ctx.guild.id)
        tourney = get_server_tournament(server_id)
        if not tourney: return await ctx.send("❌ No tournament exists.")
        if not self._is_tourney_mgr(ctx, tourney): return await ctx.send("❌ Managers only.")
        if mode and mode.lower() in ("off", "disable", "none", "remove", "stop"):
            tourney.pop("log_channel", None)
            save_tournament(tourney)
            return await ctx.send("🛑 Tournament logging disabled.")
        tourney["log_channel"] = str(ctx.channel.id)
        save_tournament(tourney)
        await ctx.send(f"📝 Tournament actions will now be logged in {ctx.channel.mention}.\n-# Use `cvt set_log_channel off` to stop.")

    @tournament.command(name="injuries", aliases=["injury_status", "injury_list"],
                        help="View who's currently injured and the tournament's injury chance tier (High/Low).\nUsage: tournament injuries")
    async def t_injuries(self, ctx):
        server_id = str(ctx.guild.id)
        tourney = get_server_tournament(server_id)
        if not tourney: return await ctx.send("❌ No tournament exists.")
        enabled = tourney.get("injuries_enabled", False)
        tier_label = "High" if tourney.get("injury_tier") == "high" else "Low"
        if not enabled:
            return await ctx.send("🚑 **Injuries: OFF** for this tournament.")
        hurt = []
        for team in tourney.get("teams", []):
            for p in team.get("squad", []):
                if p.get("injured"):
                    left = p.get("injury_matches_left", p.get("injury_severity", 1))
                    m_word = "team match" if left == 1 else "team matches"
                    hurt.append(f"• **{p['name']}** ({team['name']}) — out for **{left}** more {m_word}")
        header = f"🚑 **Injuries: ON** ({tier_label} chance)\n"
        if not hurt:
            return await ctx.send(header + "✅ No players currently injured.")
        listing = "\n".join(hurt[:25])
        if len(hurt) > 25:
            listing += f"\n… and {len(hurt) - 25} more"
        await ctx.send(header + listing)

    @tournament.command(name="remove_injury", help="[MANAGER] Manually clear a player's injury.\nUsage: cvt remove_injury \"<team_name>\" \"<player_name>\"")
    async def t_remove_injury(self, ctx, team_name: str, player_name: str):
        server_id = str(ctx.guild.id)
        tourney = get_server_tournament(server_id)
        if not tourney: return await ctx.send("❌ No tournament exists.")
        is_mgr = (ctx.author.id in OWNER_IDS) or ctx.author.guild_permissions.administrator or (str(ctx.author.id) in tourney.get("managers", []))
        if not is_mgr: return await ctx.send("❌ Managers only.")
        team = self._team_by_ref(ctx, tourney, team_name)
        if not team: return await ctx.send(f"❌ Team **{team_name}** not found (use the team name or ping its @owner).")
        player = next((p for p in team.get("squad", []) if p["name"].lower() == player_name.lower()), None)
        if not player: return await ctx.send(f"❌ Player **{player_name}** not found in **{team['name']}**.")
        if not player.get("injured"): return await ctx.send(f"ℹ️ **{player['name']}** is not currently injured.")
        player.pop("injured", None)
        player.pop("injury_until_match", None)
        player.pop("injury_severity", None)
        player.pop("injury_matches_left", None)
        tourney["pending_injury_news"] = [
            n for n in tourney.get("pending_injury_news", [])
            if not (n["team"] == team["name"] and n["player"] == player["name"])
        ]
        save_tournament(tourney)
        await ctx.send(f"✅ Injury cleared for **{player['name']}** ({team['name']}).")

    @tournament.command(name="clear_injuries", aliases=["clearinjuries", "clear_all_injuries", "heal_all"],
                        help="[MANAGER] Clear EVERY injury in the tournament at once.\nUsage: cvt clear_injuries")
    async def t_clear_injuries(self, ctx):
        server_id = str(ctx.guild.id)
        tourney = get_server_tournament(server_id)
        if not tourney: return await ctx.send("❌ No tournament exists.")
        is_mgr = (ctx.author.id in OWNER_IDS) or ctx.author.guild_permissions.administrator or (str(ctx.author.id) in tourney.get("managers", []))
        if not is_mgr: return await ctx.send("❌ Managers only.")
        healed = []
        for team in tourney.get("teams", []):
            for p in team.get("squad", []):
                if p.get("injured"):
                    p.pop("injured", None)
                    p.pop("injury_until_match", None)
                    p.pop("injury_severity", None)
                    p.pop("injury_matches_left", None)
                    healed.append(f"**{p['name']}** ({team['name']})")
        tourney["pending_injury_news"] = []
        if not healed:
            return await ctx.send("ℹ️ No injured players — the tournament is fully fit.")
        save_tournament(tourney)
        listing = "\n".join(f"• {h}" for h in healed[:25])
        if len(healed) > 25:
            listing += f"\n… and {len(healed) - 25} more"
        await ctx.send(f"🏥 **All injuries cleared!** {len(healed)} player{'s' if len(healed) != 1 else ''} back to full fitness:\n{listing}")

    @tournament.command(name="add_injury", help="[MANAGER] Manually injure a player for N matches.\nUsage: cvt add_injury \"<team_name>\" \"<player_name>\" [matches=1]")
    async def t_add_injury(self, ctx, team_name: str, player_name: str, matches: int = 1):
        server_id = str(ctx.guild.id)
        tourney = get_server_tournament(server_id)
        if not tourney: return await ctx.send("❌ No tournament exists.")
        is_mgr = (ctx.author.id in OWNER_IDS) or ctx.author.guild_permissions.administrator or (str(ctx.author.id) in tourney.get("managers", []))
        if not is_mgr: return await ctx.send("❌ Managers only.")
        team = self._team_by_ref(ctx, tourney, team_name)
        if not team: return await ctx.send(f"❌ Team **{team_name}** not found (use the team name or ping its @owner).")
        player = next((p for p in team.get("squad", []) if p["name"].lower() == player_name.lower()), None)
        if not player: return await ctx.send(f"❌ Player **{player_name}** not found in **{team['name']}**.")
        if player.get("injured"): return await ctx.send(f"ℹ️ **{player['name']}** is already injured. Use `cvt remove_injury` first to change it.")
        matches = max(1, min(matches, 10))
        team_pending = [m for m in tourney.get("schedule", [])
                        if m["status"] == "pending" and (m["team1"] == team["name"] or m["team2"] == team["name"])]
        sev = min(matches, len(team_pending)) if team_pending else matches
        if sev <= 0:
            return await ctx.send(f"ℹ️ **{team['name']}** has no pending matches to sit out.")
        player["injured"] = True
        player["injury_severity"] = sev
        player["injury_matches_left"] = sev
        if team_pending:
            player["injury_until_match"] = team_pending[sev - 1]["match_id"]
        save_tournament(tourney)
        m_word = "match" if sev == 1 else "matches"
        # Report to the injury channel, mirroring an auto-rolled injury.
        report = f"🚑 **Injury Report:**\n• **{player['name']}** ({team['name']}) — ruled out for their next **{sev}** team {m_word}"
        owner_id = team.get("owner_id")
        if owner_id:
            report += f"\n<@{owner_id}>"
        inj_ch_id = tourney.get("injury_channel_id")
        announce_ch = (self.bot.get_channel(int(inj_ch_id)) if inj_ch_id else None) or ctx.channel
        try:
            await announce_ch.send(report)
        except Exception as _e:
            print(f"Injury report send failed: {_e}")
        await ctx.send(f"✅ **{player['name']}** ({team['name']}) injured for **{sev}** {m_word}.")

    @tournament.command(name="match_scorecard", help="View the scorecard image for a completed match.\nUsage: tournament match_scorecard <match_id>")
    async def t_match_scorecard(self, ctx, match_id: int):
        server_id = str(ctx.guild.id)
        tourney = get_server_tournament(server_id)
        if not tourney: return await ctx.send("❌ No tournament exists.")
        m = next((x for x in tourney.get("schedule", []) if x["match_id"] == match_id), None)
        if not m: return await ctx.send(f"❌ Match #{match_id} not found.")
        if m["status"] != "completed": return await ctx.send(f"❌ Match #{match_id} hasn't been completed yet.")
        r = m["result"]
        t1_s    = f"{r['t1_runs']}/{r['t1_wickets']}"
        t2_s    = f"{r['t2_runs']}/{r['t2_wickets']}"
        r_label = m.get("round", f"Match {m['match_id']}")
        # A Test result stores both innings summed, so label it as an aggregate and show
        # the engine's verdict - "TIE" alone would read as a tie on a drawn Test.
        _rtxt = r.get("result_text")
        _agg  = " *(both innings)*" if _rtxt else ""
        _verdict = f"🏆 **{_rtxt}**" if _rtxt else f"🏆 Winner: **{r['winner']}**"
        embed = discord.Embed(
            title=f"Match #{match_id} — {r_label}",
            description=f"**{m['team1']}** {t1_s}  vs  **{m['team2']}** {t2_s}{_agg}\n{_verdict}",
            color=discord.Color.orange()
        )
        embed.set_footer(text=tourney["name"])
        full_data = reconstruct_scorecard_data(tourney, m)
        if full_data:
            sent = False
            try:
                img_buf = None
                if tourney.get("tournament_type") == "ccodi":
                    try:
                        img_buf = await run_render(generate_ccodi_scorecard_from_data, full_data)
                    except Exception as _ce:
                        print(f"CCODI stored-card render failed, using generic: {_ce}")
                elif tourney.get("tournament_type") == "tbecs":
                    try:
                        img_buf = await run_render(generate_tbecs_scorecard_from_data, full_data)
                    except Exception as _ce:
                        print(f"TBECS stored-card render failed, using generic: {_ce}")
                if img_buf is None:
                    img_buf = await run_render(generate_scorecard_from_data, full_data)
                file = discord.File(fp=img_buf, filename=f"scorecard_m{match_id}.png")
                await ctx.send(embed=embed, file=file)
                sent = True
            except Exception as _e:
                print(f"Scorecard image render failed for match {match_id}: {_e}")
            try:
                card_embeds = build_stored_scorecard_embeds(full_data)
                if card_embeds:
                    await ctx.send(embeds=card_embeds)
                    sent = True
            except Exception as _e:
                print(f"Text scorecard render failed for match {match_id}: {_e}")
            if sent:
                return
        embed.add_field(name="No scorecard", value="No scorecard data saved for this match.", inline=False)
        await ctx.send(embed=embed)

    @tournament.command(name="dev_setup", help="[OWNER] Instantly fill teams with random squads and auto-start. Usage: tournament dev_setup [no]")
    async def t_dev_setup(self, ctx, auto_start: str = "yes"):
        if ctx.author.id not in OWNER_IDS:
            return await ctx.send("❌ Owner only.")
        server_id = str(ctx.guild.id)
        tourney = get_server_tournament(server_id)
        if not tourney:
            return await ctx.send("❌ No tournament found. Run `cv tournament create` first.")
        if tourney["status"] != "registration":
            return await ctx.send("❌ Tournament already started. Use `cv tournament force_delete` first.")

        db_players = get_all_players()
        if len(db_players) < 11:
            return await ctx.send("❌ Not enough players in the database.")

        # Curated pool from draft_pool.txt: use ONLY the players listed there
        #    (one per line, flag emoji ignored). Category headers and any name not found in
        # the DB are skipped silently - never crashes on a missing/misspelt player.
        def _strip_emoji(s):
            keep = []
            for c in s:
                o = ord(c)
                if (0x1F000 <= o <= 0x1FAFF or 0x1F1E6 <= o <= 0x1F1FF or 0x2600 <= o <= 0x27BF
                        or 0xFE00 <= o <= 0xFE0F or o == 0x200D or 0xE0000 <= o <= 0xE007F
                        or 0x2B00 <= o <= 0x2BFF or 0x2190 <= o <= 0x21FF):
                    continue
                keep.append(c)
            return "".join(keep).strip()
        def _has_emoji(s):
            return any(0x1F000 <= ord(c) <= 0x1FAFF or 0x1F1E6 <= ord(c) <= 0x1F1FF
                       or 0xE0000 <= ord(c) <= 0xE007F for c in s)

        db_players = list(db_players)
        _skipped = 0
        _used_curated = False
        try:
            if tourney.get("tournament_type") in ("ccodi", "tbecs"):
                raise FileNotFoundError   # CCODI/TBECS draft straight from the full player DB
                                          # (TBECS needs 54x20 = 1080 players - curated pool is too small)
            with open("data/draft_pool.txt", encoding="utf-8") as _fh:
                _lines = _fh.read().splitlines()
            _dbmap = {p["name"].lower(): p for p in db_players}
            _curated, _seen = [], set()
            for _ln in _lines:
                if not _has_emoji(_ln):          # category header / blank -> ignore
                    continue
                _nm = _strip_emoji(_ln)
                if not _nm:
                    continue
                _p = _dbmap.get(_nm.lower())
                if _p:
                    if _p["name"] not in _seen:
                        _curated.append(_p); _seen.add(_p["name"])
                else:
                    _skipped += 1                # listed but not in DB -> skip
            if len(_curated) >= 11:
                db_players = _curated            # use the curated set as the draft pool
                _used_curated = True
        except FileNotFoundError:
            pass                                 # no file -> fall back to the full DB
        _pool_note = (f"\n📋 Used **{len(db_players)}** curated players from the list · skipped **{_skipped}** not in DB."
                      if _used_curated else "")

        t_type = tourney.get("tournament_type", "round_robin")
        min_s  = tourney.get("min_squad", 11)
        max_s  = tourney.get("max_squad", 15)

        if t_type == "t20_world_cup":
            team_config = [
                ("India", "A"), ("Pakistan", "A"), ("Australia", "A"), ("England", "A"),
                ("New Zealand", "B"), ("South Africa", "B"), ("West Indies", "B"), ("Sri Lanka", "B"),
                ("Bangladesh", "C"), ("Afghanistan", "C"), ("Zimbabwe", "C"), ("Ireland", "C"),
                ("Scotland", "D"), ("Netherlands", "D"), ("Namibia", "D"), ("Uganda", "D"),
            ]
        elif t_type == "acl":
            team_config = [
                ("Bangalore Knights", None), ("Mumbai Marathas", None), ("Karachi Supernovas", None),
                ("Rome Gladiators", None), ("London Sovereigns", None), ("Paris Vanguard", None),
                ("Sydney Skyhawks", None), ("Tokyo Ninjas", None), ("Dhaka Dynamites", None),
                ("New York Empires", None), ("Los Angeles Vipers", None), ("Cape Town Cobalts", None),
                ("Kingston Calypso", None), ("Cairo Pharaohs", None),
            ]
        elif t_type == "ccodi":
            team_config = [
                ("India", "A"), ("Australia", "A"), ("England", "A"), ("New Zealand", "A"), ("Pakistan", "A"),
                ("South Africa", "B"), ("Sri Lanka", "B"), ("Bangladesh", "B"), ("West Indies", "B"), ("Afghanistan", "B"),
            ]
        elif t_type == "tbecs":
            # 54 generated city sides; the 2 GOAT XIs are re-appended after the draft.
            from league.tbecs_manager import TBECS_CONFIG as _TBC
            _cities = ["Mumbai", "Delhi", "Chennai", "Kolkata", "Punjab", "Jaipur", "Bangalore",
                       "Hyderabad", "Gujarat", "Lucknow", "Goa", "Kerala", "Pune", "Indore",
                       "Nagpur", "Surat", "Kanpur", "Patna", "Bhopal", "Ranchi", "Raipur",
                       "Amritsar", "Varanasi", "Agra", "Meerut", "Thane", "Nashik", "Vadodara",
                       "Rajkot", "Madurai", "Mysore", "Hubli", "Vizag", "Guntur", "Warangal",
                       "Cuttack", "Rourkela", "Durgapur", "Asansol", "Siliguri", "Gaya",
                       "Dhanbad", "Jamshedpur", "Bokaro", "Aligarh", "Bareilly", "Moradabad",
                       "Saharanpur", "Gorakhpur", "Jhansi", "Ajmer", "Udaipur", "Kochi", "Trichy"]
            _sfx = ["Titans", "Riders", "Blasters", "Kings", "Panthers", "Falcons"]
            team_config = [(f"{c} {_sfx[i % len(_sfx)]}", None)
                           for i, c in enumerate(_cities[:_TBC["addable_teams"]])]
        else:
            team_config = [
                ("Thunder Kings", None), ("Lightning Bolts", None), ("Storm Riders", None),
                ("Fire Hawks", None), ("Ice Wolves", None), ("Steel Giants", None),
                ("Golden Lions", None), ("Silver Eagles", None),
            ]
            # Custom: exactly groups x teams_per_group sides, letters stamped when
            # the config wants manual assignment (random draws letter at start).
            if t_type == "custom":
                cfg = tourney.get("custom_config") or {}
                st0 = (cfg.get("stages") or [{}])[0]
                g, tpg = st0.get("groups", 2), st0.get("teams_per_group", 4)
                pool = [n for n, _ in team_config] + [f"Custom XI {i}" for i in range(1, g * tpg + 1)]
                manual = st0.get("assignment") == "manual" and g > 1
                team_config = [(pool[i], custom_stage_letters(st0)[i // tpg] if manual else None)
                               for i in range(g * tpg)]

        # Snake draft from one ranked pool: prioritises high-rated players, balances the
        # teams, and guarantees every player is dealt to ONLY ONE team (no shared players).
        # Rating DOMINATES (small ±2.5 jitter only breaks near-ties) so every genuinely good
        # player is guaranteed into the drafted pool - the top (teams × squad) all get a squad,
        # and _best_xi then puts the best of each squad into the XI that actually plays.
        num_teams = len(team_config)
        ranked = sorted(db_players, key=lambda p: _player_overall(p) + random.uniform(-2.5, 2.5), reverse=True)
        # The pool lists some players once per league -> dedupe by name AFTER ranking
        # (highest-rated copy survives) so no two teams draft "the same" player. With
        # 54 TBECS teams the draft digs ~1080 deep, where the duplicates live.
        _seen_names = set()
        ranked = [p for p in ranked
                  if p["name"].lower() not in _seen_names and not _seen_names.add(p["name"].lower())]
        squads = [[] for _ in range(num_teams)]
        _idx = 0
        for _rnd in range(max_s):
            order = range(num_teams) if _rnd % 2 == 0 else range(num_teams - 1, -1, -1)
            for _t in order:
                if _idx >= len(ranked):
                    break
                squads[_t].append(ranked[_idx]); _idx += 1
        tourney["teams"] = []
        for _i, (name, grp) in enumerate(team_config):
            tourney["teams"].append({"name": name, "owner_id": str(ctx.author.id), "squad": squads[_i], "group": grp})
        if t_type == "tbecs":
            # The reset above wiped the pre-seeded GOAT XIs - restore them (fixed
            # 99/99 squads, one per group at the split).
            from league.tbecs_manager import build_goat_teams
            tourney["teams"] += build_goat_teams(ADMIN_DISCORD_ID)

        should_start = auto_start.lower() not in ("no", "false", "0")
        if not should_start:
            save_tournament(tourney)
            return await ctx.send(f"✅ **Dev Setup Complete!** Added {len(tourney['teams'])} teams. Run `cv tournament start` when ready.{_pool_note}")

        # Auto-start via the shared generator (which also applies the conditions mode).
        # For home-pitch mode, give any team without one a random standard home pitch so
        # dev_setup remains one-shot.
        if tourney.get("conditions_mode") == "home":
            for _t in tourney["teams"]:
                if not canonical_pitch(_t.get("home_pitch")):
                    _t["home_pitch"] = random.choice(["Flat", "Dead", "Hard", "Green", "Dusty"])
        # Linked stadiums: invent a ground + pitch per team so dev_setup stays one-shot.
        if tourney.get("stadium_mode") == "linked":
            _pitches = ["Flat", "Dead", "Hard", "Green", "Dusty", "Slow", "Turning", "Bouncy"]
            for _i, _t in enumerate(tourney["teams"]):
                if not _t.get("home_stadium"):
                    _t["home_stadium"] = f"{_t['name']} Stadium"
                if not canonical_pitch(_t.get("home_pitch")):
                    _t["home_pitch"] = _pitches[_i % len(_pitches)]
        save_tournament(tourney)
        await ctx.send(f"⚡ **Dev Setup** — added **{len(tourney['teams'])}** teams. Generating…{_pool_note}")
        await self._generate_and_start(ctx.channel, tourney)

    @tournament.command(name="next_match", aliases=["nm"], help="[OWNER] Launch your team's next pending match.\nUsage: tournament next_match")
    async def t_next_match(self, ctx):
        server_id = str(ctx.guild.id)
        tourney = get_server_tournament(server_id)
        if not tourney: return await ctx.send("❌ No tournament exists.")
        if tourney["status"] != "active": return await ctx.send("❌ Tournament is not active.")
        my_team = next((t for t in tourney["teams"] if t["owner_id"] == str(ctx.author.id)), None)
        if not my_team: return await ctx.send("❌ You are not a Team Owner in this tournament.")
        my_matches = [m for m in tourney.get("schedule", []) if m["status"] == "pending" and (m["team1"] == my_team["name"] or m["team2"] == my_team["name"])]
        if not my_matches: return await ctx.send(f"✅ **{my_team['name']}** has no pending matches right now!")
        # Under an order policy, pick my earliest LAUNCHABLE match (not just earliest).
        match, gate_msg = None, ""
        for m in my_matches:
            ok, gate_msg = match_order_gate(tourney, m)
            if ok:
                match = m
                break
        if match is None:
            return await ctx.send(gate_msg)
        busy = _channel_busy_msg(ctx.channel.id)
        if busy:
            return await ctx.send(busy)
        r_label = f"Round {match['round']}" if isinstance(match['round'], int) else match['round']
        await ctx.send(f"🚀 **Launching Match {match['match_id']} ({r_label})...**")
        self.bot.dispatch("start_tournament_match", ctx.channel, ctx.author.id, tourney, match)

    @tournament.command(name="award_win", aliases=["walkover", "award"], help="[MANAGER] Award a match to a team — pure walkover: 2 points & a W, no stats, no NRR impact.\nUsage: tournament award_win <match_id> <team>")
    async def t_award_win(self, ctx, match_id: int, *, team_name: str):
        server_id = str(ctx.guild.id)
        tourney = get_server_tournament(server_id)
        if not tourney: return await ctx.send("❌ No tournament exists.")
        is_mgr = (ctx.author.id in OWNER_IDS) or (ctx.author.guild_permissions.administrator) or (str(ctx.author.id) in tourney.get("managers", []))
        if not is_mgr: return await ctx.send("❌ Managers only.")
        if tourney["status"] != "active": return await ctx.send("❌ Tournament is not active.")
        m_data = next((m for m in tourney.get("schedule", []) if m.get("match_id") == match_id), None)
        if not m_data: return await ctx.send(f"❌ Match #{match_id} not found.")
        if m_data["status"] == "completed": return await ctx.send(f"❌ Match #{match_id} is already completed. (`cvt redo {match_id}` first to replay/re-award.)")
        if m_data["status"] == "locked":
            return await ctx.send(f"❌ Match #{match_id} is **locked** — its teams aren't decided yet.")
        t1_name, t2_name = m_data["team1"], m_data["team2"]
        winner = next((n for n in (t1_name, t2_name) if n.lower() == team_name.strip().lower()), None)
        if not winner:
            return await ctx.send(f"❌ **{team_name}** isn't in this match. It's **{t1_name}** vs **{t2_name}**.")
        loser = t2_name if winner == t1_name else t1_name

        view = SquadConfirmView(ctx.author.id)
        prompt = await ctx.send(
            f"⚠️ Award **Match #{match_id}** ({t1_name} vs {t2_name}) to **{winner}** as a **walkover**?\n"
            f"• {winner}: +1 W, +2 points · {loser}: +1 L\n"
            f"• **No player stats, no NRR impact** for either side.", view=view)
        await view.wait()
        if not view.value:
            return await prompt.edit(content="❌ Award cancelled — match left as-is.", view=None)

        # Walkover result: zero runs/balls contribute nothing to NRR (0 runs over 0 overs),
        # no batted_first -> venue stats skip it, no stats_delta -> nothing on leaderboards.
        m_data["status"] = "completed"
        m_data["result"] = {
            "winner": winner, "loser": loser, "format_overs": tourney.get("format_overs", 20),
            "t1_runs": 0, "t1_wickets": 0, "t1_balls": 0,
            "t2_runs": 0, "t2_wickets": 0, "t2_balls": 0,
            "walkover": True, "stats_delta": None,
        }
        tourney["current_match_idx"] = tourney.get("current_match_idx", 0) + 1

        # Knockout / bracket progression - same paths a played match triggers.
        t_type = tourney.get("tournament_type", "round_robin")
        if t_type == "tbecs":
            pass   # TBECS never auto-advances - owner runs `cvt tbecs_next`
        elif t_type == "acl":
            _acl_try_advance(tourney)
        elif t_type == "ipl":
            ipl_try_advance(tourney)
        elif t_type == "custom":
            custom_try_advance(tourney)
        else:
            tc = self.bot.cogs.get("TournamentCog")
            if t_type == "t20_world_cup" and tc:
                tc._try_generate_semis(tourney)
            sf1 = next((m for m in tourney["schedule"] if m.get("round") == "Semi-Final 1"), None)
            sf2 = next((m for m in tourney["schedule"] if m.get("round") == "Semi-Final 2"), None)
            if sf1 and sf2 and sf1["status"] == "completed" and sf2["status"] == "completed":
                if not any(m.get("round") == "Final" for m in tourney["schedule"]):
                    tourney["schedule"].append({"match_id": _tm_next_mid(tourney), "round": "Final", "stage": "knockout",
                                                "team1": sf1["result"]["winner"], "team2": sf2["result"]["winner"],
                                                "status": "pending", "result": None})
            final_m = next((m for m in tourney["schedule"] if m.get("round") == "Final"), None)
            if final_m and final_m["status"] == "completed" and tourney["status"] != "completed":
                tourney["status"] = "completed"
        assign_tournament_conditions(tourney)
        save_tournament(tourney)
        r_label = f"Round {m_data['round']}" if isinstance(m_data['round'], int) else m_data['round']
        await prompt.edit(content=(f"🏆 **Match #{match_id}** ({r_label}) awarded to **{winner}** — walkover recorded.\n"
                                   f"Points table gets the W/L; player stats and NRR are untouched."), view=None)

    @tournament.command(name="scorecard_channel", aliases=["scc", "set_scorecard_channel"], help="[MANAGER] Auto-post every completed match's scoreboard image to a channel (off to disable).\nUsage: tournament scorecard_channel <#channel | off>")
    async def t_scorecard_channel(self, ctx, target: str):
        server_id = str(ctx.guild.id)
        tourney = get_server_tournament(server_id)
        if not tourney: return await ctx.send("❌ No tournament exists.")
        is_mgr = (ctx.author.id in OWNER_IDS) or (ctx.author.guild_permissions.administrator) or (str(ctx.author.id) in tourney.get("managers", []))
        if not is_mgr: return await ctx.send("❌ Managers only.")
        if target.strip().lower() in ("off", "none", "clear", "disable"):
            tourney.pop("scorecard_channel_id", None)
            save_tournament(tourney)
            return await ctx.send("🔕 Scorecard channel cleared — match images no longer auto-post.")
        ch = None
        if ctx.message.channel_mentions:
            ch = ctx.message.channel_mentions[0]
        elif target.strip().isdigit():
            ch = ctx.guild.get_channel(int(target.strip()))
        if ch is None:
            return await ctx.send("❌ Mention a channel (`cvt scorecard_channel #match-gallery`) or pass its ID, or `off` to disable.")
        tourney["scorecard_channel_id"] = str(ch.id)
        save_tournament(tourney)
        await ctx.send(f"🖼️ **Scorecard channel set:** every completed match's scoreboard image now auto-posts to {ch.mention} "
                       f"(real matches and sims alike).\n-# `cvt post_scorecards {ch.mention}` back-fills matches already played.")

    @tournament.command(name="post_scorecards", aliases=["dump_scorecards", "scorecards_dump", "psc"], help="[MANAGER] Slowly post EVERY completed match's scoreboard image to a channel — the tournament's permanent gallery/archive. Works after the tournament has finished.\nUsage: tournament post_scorecards [#channel]")
    async def t_post_scorecards(self, ctx, target: str = None):
        server_id = str(ctx.guild.id)
        tourney = get_server_tournament(server_id)
        if not tourney: return await ctx.send("❌ No tournament exists.")
        is_mgr = (ctx.author.id in OWNER_IDS) or (ctx.author.guild_permissions.administrator) or (str(ctx.author.id) in tourney.get("managers", []))
        if not is_mgr: return await ctx.send("❌ Managers only.")
        # NOTE: deliberately NO status check - this is the post-tournament archive dump.

        ch = None
        if ctx.message.channel_mentions:
            ch = ctx.message.channel_mentions[0]
        elif target and target.strip().isdigit():
            ch = ctx.guild.get_channel(int(target.strip()))
        elif target is None:
            sc_id = tourney.get("scorecard_channel_id")
            ch = self.bot.get_channel(int(sc_id)) if sc_id else ctx.channel
        if ch is None:
            return await ctx.send("❌ Couldn't resolve that channel — mention it like `cvt post_scorecards #gallery`.")

        done_matches = sorted((m for m in tourney.get("schedule", []) if m.get("status") == "completed"),
                              key=lambda m: m.get("match_id", 0))
        if not done_matches:
            return await ctx.send("❌ No completed matches to post yet.")

        est = len(done_matches) * 2
        status = await ctx.send(f"🖼️ Posting **{len(done_matches)}** match scoreboards to {ch.mention}, one by one "
                                f"(~{est // 60}m {est % 60}s — paced so Discord doesn't rate-limit)…")
        header = f"📚 **{tourney['name']} — Match Archive** ({len(done_matches)} matches)"
        try:
            await ch.send(header)
        except Exception as e:
            return await status.edit(content=f"❌ Can't post in {ch.mention}: {e}")

        posted = skipped = 0
        for i, m in enumerate(done_matches, 1):
            # Fresh lookup guard: bail out cleanly if the tournament vanishes mid-dump.
            if get_server_tournament(server_id) is not tourney:
                break
            try:
                full = reconstruct_scorecard_data(tourney, m)
                if not full:
                    skipped += 1          # walkovers / manually-recorded results have no card
                    continue
                buf = None
                if tourney.get("tournament_type") == "ccodi":
                    try:
                        buf = await run_render(generate_ccodi_scorecard_from_data, full)
                    except Exception as _ce:
                        print(f"CCODI stored-card render failed, using generic: {_ce}")
                if buf is None:
                    buf = await run_render(generate_scorecard_from_data, full)
                r_label = f"Round {m['round']}" if isinstance(m.get("round"), int) else m.get("round", "")
                await ch.send(f"**Match #{m['match_id']}** · {r_label}",
                              file=discord.File(fp=buf, filename=f"scorecard_m{m['match_id']}.png"))
                posted += 1
            except Exception as e:
                skipped += 1
                print(f"post_scorecards failed for match {m.get('match_id')}: {e}")
            # Pacing: one image every ~2s keeps well inside Discord's rate limits
            # even for a 132-match season dump.
            await asyncio.sleep(2.0)
            if i % 20 == 0:
                try:
                    await status.edit(content=f"🖼️ Posting to {ch.mention}… **{i}/{len(done_matches)}** done.")
                except discord.HTTPException:
                    pass

        note = f"  ·  ⚠️ {skipped} without stored card data (walkovers/manual results)" if skipped else ""
        await status.edit(content=f"✅ **Archive complete:** {posted} scoreboards posted to {ch.mention}{note}.")

    @tournament.command(name="lock_stats", aliases=["lockstats", "stats_lock"], help="[MANAGER] Freeze the player-stats table — matches played while locked record NO player stats (points/NRR still count).\nUsage: tournament lock_stats")
    async def t_lock_stats(self, ctx):
        server_id = str(ctx.guild.id)
        tourney = get_server_tournament(server_id)
        if not tourney: return await ctx.send("❌ No tournament exists.")
        is_mgr = (ctx.author.id in OWNER_IDS) or (ctx.author.guild_permissions.administrator) or (str(ctx.author.id) in tourney.get("managers", []))
        if not is_mgr: return await ctx.send("❌ Managers only.")
        if tourney.get("stats_locked"):
            return await ctx.send("🔒 The stats table is **already locked**. `cvt unlock_stats` to resume recording.")
        tourney["stats_locked"] = True
        save_tournament(tourney)
        await ctx.send("🔒 **Stats table LOCKED** — matches played from now on won't add to any player's tournament stats "
                       "(results, points and NRR still count). `cvt unlock_stats` to resume.")

    @tournament.command(name="unlock_stats", aliases=["unlockstats", "stats_unlock"], help="[MANAGER] Resume recording player stats after a lock.\nUsage: tournament unlock_stats")
    async def t_unlock_stats(self, ctx):
        server_id = str(ctx.guild.id)
        tourney = get_server_tournament(server_id)
        if not tourney: return await ctx.send("❌ No tournament exists.")
        is_mgr = (ctx.author.id in OWNER_IDS) or (ctx.author.guild_permissions.administrator) or (str(ctx.author.id) in tourney.get("managers", []))
        if not is_mgr: return await ctx.send("❌ Managers only.")
        if not tourney.get("stats_locked"):
            return await ctx.send("🔓 The stats table isn't locked.")
        tourney["stats_locked"] = False
        save_tournament(tourney)
        await ctx.send("🔓 **Stats table UNLOCKED** — player stats record normally again. "
                       "*(Matches played during the lock stay excluded.)*")

    @tournament.command(name="rebuild_stats", aliases=["rebuildstats", "fix_stats", "recount_stats"],
                        help="[MANAGER] Recompute the whole player-stats leaderboard from the schedule — fixes double-counted stats from a match that was recorded twice.\nUsage: tournament rebuild_stats")
    async def t_rebuild_stats(self, ctx):
        server_id = str(ctx.guild.id)
        tourney = get_server_tournament(server_id)
        if not tourney: return await ctx.send("❌ No tournament exists.")
        is_mgr = (ctx.author.id in OWNER_IDS) or (ctx.author.guild_permissions.administrator) or (str(ctx.author.id) in tourney.get("managers", []))
        if not is_mgr: return await ctx.send("❌ Managers only.")

        counted, exact, approx, players = rebuild_tournament_stats(tourney)
        save_tournament(tourney)
        msg = (f"🧮 **Leaderboard rebuilt from the schedule.**\n"
               f"• Counted **{counted}** completed match{'es' if counted != 1 else ''} — each contributes exactly once, "
               f"so any double-counted stats are now corrected.\n"
               f"• **{players}** players tallied.")
        if approx:
            msg += (f"\n⚠️ {approx} older match{'es' if approx != 1 else ''} had no exact stats snapshot — those were "
                    f"rebuilt best-effort from their scorecards (a benched player's match count may be off by a little).")
        msg += "\n📊 `cvt leaderboard` to check · points & NRR were never affected (they come straight from results)."
        await ctx.send(msg)

    @tournament.command(name="admin_record_result", help="[MANAGER] Manually record a match result.\nUsage: tournament admin_record_result <id> <winner> <t1_r> <t1_w> <t1_b> <t2_r> <t2_w> <t2_b>")
    async def t_admin_record_result(self, ctx, match_id: int, winner: str, t1_runs: int, t1_wickets: int, t1_balls: int, t2_runs: int, t2_wickets: int, t2_balls: int):
        server_id = str(ctx.guild.id)
        tourney = get_server_tournament(server_id)
        is_mgr = (ctx.author.id in OWNER_IDS) or (ctx.author.guild_permissions.administrator) or (tourney and str(ctx.author.id) in tourney.get("managers", []))
        if not tourney: return await ctx.send("❌ No tournament exists.")
        if not is_mgr: return await ctx.send("❌ Managers only.")
        if tourney["status"] != "active": return await ctx.send("❌ Tournament is not active.")
        m_data = next((m for m in tourney.get("schedule", []) if m["match_id"] == match_id), None)
        if not m_data: return await ctx.send(f"❌ Match ID {match_id} not found.")
        if m_data["status"] == "completed": return await ctx.send(f"❌ Match {match_id} already completed.")
        if m_data["status"] == "locked":
            return await ctx.send(f"❌ Match {match_id} is **locked** — its teams aren't decided yet (waiting on earlier results).")
        t1_name, t2_name = m_data["team1"], m_data["team2"]
        winner_clean = winner.strip()
        if winner_clean not in (t1_name, t2_name, "TIE"):
            return await ctx.send(f"❌ Winner must be **{t1_name}**, **{t2_name}**, or **TIE**.")
        loser_clean = None
        if winner_clean in (t1_name, t2_name):
            loser_clean = t2_name if winner_clean == t1_name else t1_name
        m_data["status"] = "completed"
        m_data["result"] = {
            "winner": winner_clean, "loser": loser_clean, "format_overs": tourney.get("format_overs", 20),
            "t1_runs": t1_runs, "t1_wickets": t1_wickets, "t1_balls": t1_balls,
            "t2_runs": t2_runs, "t2_wickets": t2_wickets, "t2_balls": t2_balls,
        }
        tourney["current_match_idx"] = tourney.get("current_match_idx", 0) + 1
        if tourney.get("tournament_type") == "tbecs":
            pass   # TBECS never auto-advances - owner runs `cvt tbecs_next`
        elif tourney.get("tournament_type") == "acl":
            _acl_try_advance(tourney)
        elif tourney.get("tournament_type") == "ipl":
            ipl_try_advance(tourney)
        elif tourney.get("tournament_type") == "custom":
            custom_try_advance(tourney)
            assign_tournament_conditions(tourney)
        else:
            sf1 = next((m for m in tourney["schedule"] if m["round"] == "Semi-Final 1"), None)
            sf2 = next((m for m in tourney["schedule"] if m["round"] == "Semi-Final 2"), None)
            if sf1 and sf2 and sf1["status"] == "completed" and sf2["status"] == "completed":
                if not any(m["round"] == "Final" for m in tourney["schedule"]):
                    tourney["schedule"].append({"match_id": _tm_next_mid(tourney), "round": "Final", "stage": "knockout", "team1": sf1["result"]["winner"], "team2": sf2["result"]["winner"], "status": "pending", "result": None})
            final_m = next((m for m in tourney["schedule"] if m["round"] == "Final"), None)
            if final_m and final_m["status"] == "completed":
                tourney["status"] = "completed"
        save_tournament(tourney)
        overs1 = f"{t1_balls//6}.{t1_balls%6}"; overs2 = f"{t2_balls//6}.{t2_balls%6}"
        r_label = f"Round {m_data['round']}" if isinstance(m_data['round'], int) else m_data['round']
        await ctx.send(embed=discord.Embed(title=f"✅ Match {match_id} Result Recorded", description=f"**{r_label}** — {t1_name} vs {t2_name}\n🏏 {t1_name}: {t1_runs}/{t1_wickets} ({overs1})\n🏏 {t2_name}: {t2_runs}/{t2_wickets} ({overs2})\n🏆 **Winner: {winner_clean}**", color=discord.Color.green()))

    @tournament.command(name="admin_restore_schedule", help="[MANAGER] Regenerate schedule (no shuffle, for post-restart).\nUsage: tournament admin_restore_schedule")
    async def t_admin_restore_schedule(self, ctx):
        server_id = str(ctx.guild.id)
        tourney = get_server_tournament(server_id)
        is_mgr = (ctx.author.id in OWNER_IDS) or (ctx.author.guild_permissions.administrator) or (tourney and str(ctx.author.id) in tourney.get("managers", []))
        if not tourney: return await ctx.send("❌ No tournament exists.")
        if not is_mgr: return await ctx.send("❌ Managers only.")
        completed = [m for m in tourney.get("schedule", []) if m["status"] == "completed"]
        if completed:
            return await ctx.send(f"⚠️ **{len(completed)} completed match(es)** found. This will wipe the schedule.\nUse `cv tournament admin_force_restore_schedule` to proceed anyway.")
        await self._do_restore_schedule_prefix(ctx, tourney)

    @tournament.command(name="admin_force_restore_schedule", help="[MANAGER] Force-regenerate schedule (wipes completed matches).\nUsage: tournament admin_force_restore_schedule")
    async def t_admin_force_restore_schedule(self, ctx):
        server_id = str(ctx.guild.id)
        tourney = get_server_tournament(server_id)
        is_mgr = (ctx.author.id in OWNER_IDS) or (ctx.author.guild_permissions.administrator) or (tourney and str(ctx.author.id) in tourney.get("managers", []))
        if not tourney: return await ctx.send("❌ No tournament exists.")
        if not is_mgr: return await ctx.send("❌ Managers only.")
        await self._do_restore_schedule_prefix(ctx, tourney)

    @tournament.command(name="leaderboard", aliases=["lb"], help="View the tournament leaderboard.\nUsage: tournament lb <runs|wickets|sr|bat_avg|fours|sixes|fifties|hundreds|econ|bowl_avg|mvp>")
    async def t_leaderboard(self, ctx, category: str = "runs"):
        server_id = str(ctx.guild.id)
        tourney = get_server_tournament(server_id)
        if not tourney: return await ctx.send("❌ No tournament exists.")
        valid_cats = {"runs", "wickets", "sr", "bat_avg", "fours", "sixes", "fifties", "hundreds", "econ", "bowl_avg", "mvp"}
        c_val = category.lower()
        if c_val not in valid_cats:
            return await ctx.send(f"❌ Invalid category. Choose from: {', '.join(sorted(valid_cats))}")
        all_players = [{"name": p_name, "team": t_name, "stats": stats} for t_name, players in tourney.get("stats", {}).items() for p_name, stats in players.items()]
        if not all_players: return await ctx.send("❌ No stats yet. Complete a match first!")

        def _mvp(s):
            sr = (s["runs"] / s["balls_faced"] * 100) if s["balls_faced"] > 0 else 0
            bat = float(s["runs"])
            if sr >= 150: bat *= 1.30
            elif sr >= 130: bat *= 1.20
            elif sr >= 110: bat *= 1.10
            elif sr < 80 and s["balls_faced"] >= 20: bat *= 0.85
            bat += s["fifties"] * 15 + s["hundreds"] * 40 + s["sixes"] * 2 + s["fours"] * 0.5
            econ = (s["runs_conceded"] / s["balls_bowled"] * 6) if s["balls_bowled"] > 0 else 9.0
            bowl = float(s["wickets"] * 40)
            if s["balls_bowled"] >= 12: bowl += max(-25.0, min(25.0, (8.0 - econ) * 5))
            return bat + bowl

        if c_val == "runs": sp = sorted(all_players, key=lambda x: x["stats"]["runs"], reverse=True)
        elif c_val == "wickets": sp = sorted(all_players, key=lambda x: x["stats"]["wickets"], reverse=True)
        elif c_val == "sr": sp = sorted([p for p in all_players if p["stats"]["runs"] >= 50], key=lambda x: (x["stats"]["runs"]/x["stats"]["balls_faced"]*100) if x["stats"]["balls_faced"] > 0 else 0, reverse=True)
        elif c_val == "bat_avg": sp = sorted([p for p in all_players if p["stats"]["runs"] >= 50], key=lambda x: x["stats"]["runs"]/max(1, x["stats"]["outs"]), reverse=True)
        elif c_val in {"fours", "sixes", "fifties", "hundreds"}: sp = sorted(all_players, key=lambda x: x["stats"][c_val], reverse=True)
        elif c_val == "econ": sp = sorted([p for p in all_players if p["stats"]["balls_bowled"] >= 30], key=lambda x: (x["stats"]["runs_conceded"]/x["stats"]["balls_bowled"]*6) if x["stats"]["balls_bowled"] > 0 else 999)
        elif c_val == "bowl_avg": sp = sorted([p for p in all_players if p["stats"]["wickets"] >= 3], key=lambda x: x["stats"]["runs_conceded"]/x["stats"]["wickets"] if x["stats"]["wickets"] > 0 else 999)
        elif c_val == "mvp": sp = sorted(all_players, key=lambda x: _mvp(x["stats"]), reverse=True)
        else: sp = []
        cat_labels = {"runs":"Most Runs","wickets":"Most Wickets","sr":"Best Strike Rate","bat_avg":"Best Batting Avg","fours":"Most Fours","sixes":"Most Sixes","fifties":"Most 50s","hundreds":"Most 100s","econ":"Best Economy","bowl_avg":"Best Bowling Avg","mvp":"MVP Score"}
        # runs / wickets / MVP -> first 50, paginated 10-per-page with buttons.
        PAGINATED = {"runs", "wickets", "mvp"}
        limit = 50 if c_val in PAGINATED else 10
        title = f"🏆 Leaderboard: {cat_labels.get(c_val, c_val)}"
        header = ("-# MVP = Runs (×SR mult) + boundary/milestone bonus + Wickets×40 + economy bonus"
                  if c_val == "mvp" else "")
        lines = []
        for i, p in enumerate(sp[:limit], 1):
            s = p["stats"]
            if c_val == "runs": val = f"**{s['runs']}** runs"
            elif c_val == "wickets": val = f"**{s['wickets']}** wkts"
            elif c_val == "sr": val = f"**{(s['runs']/s['balls_faced']*100):.1f}** SR" if s['balls_faced'] > 0 else "N/A"
            elif c_val == "bat_avg": val = f"**{s['runs']/max(1,s['outs']):.1f}** avg"
            elif c_val in {"fours","sixes","fifties","hundreds"}: val = f"**{s[c_val]}**"
            elif c_val == "econ": val = f"**{(s['runs_conceded']/s['balls_bowled']*6):.1f}** econ" if s['balls_bowled'] > 0 else "N/A"
            elif c_val == "bowl_avg": val = f"**{s['runs_conceded']/s['wickets']:.1f}** avg" if s['wickets'] > 0 else "N/A"
            elif c_val == "mvp": val = f"**{_mvp(s):.0f}** pts"
            else: val = ""
            lines.append(f"`{i:>2}.` **{p['name']}** ({p['team']}) — {val}")
        if c_val in PAGINATED:
            view = TournamentLeaderboardView(title, header, lines)
            await ctx.send(embed=view.make_embed(), view=view)
        else:
            embed = discord.Embed(title=title, color=discord.Color.gold())
            embed.description = (header + "\n" if header else "") + ("\n".join(lines) if lines else "No players qualify yet.")
            await ctx.send(embed=embed)

    @tournament.command(name="player_stats", aliases=["ps"], help="View a player's tournament stats — team optional.\nUsage: tournament player_stats <player>")
    async def t_player_stats(self, ctx, *, player_name: str):
        server_id = str(ctx.guild.id)
        tourney = get_server_tournament(server_id)
        if not tourney: return await ctx.send("❌ No tournament exists.")
        stats_map = tourney.get("stats", {})
        if not stats_map: return await ctx.send("❌ No stats yet. Complete a match first!")
        # Search every team by player name; ask which team if the name is shared.
        matches = find_player_in_tournament(tourney, player_name)
        if not matches:
            return await ctx.send(f"❌ Player '{player_name}' not found in any team.")
        if len(matches) == 1:
            t, p = matches[0]
            return await ctx.send(embed=build_player_stats_embed(stats_map[t][p], p, t))
        view = PlayerStatsTeamSelectView(stats_map, matches)
        await ctx.send(f"🔎 **{matches[0][1]}** is on multiple teams — pick which one:", view=view)

    @tournament.command(name="help_guide", aliases=["help", "commands", "guide"], help="Show the tournament commands guide.\nUsage: cvt help")
    async def t_help_guide(self, ctx):
        # Card 1: quickstart flows per event type
        qs = discord.Embed(
            title="🏆 Tournament Guide  ·  Quickstarts",
            description=("Event types: **Round Robin** · **Double Round Robin** · **T20 World Cup** (4 groups → Super 8 → KO) · "
                         "**ACL** (14 teams → League → Playoffs → Super Cup) · **CCODI** (10 teams, ODI, "
                         "2 groups of 5, round-wise double RR → Qualifiers ladder) · "
                         "**Conquest** (open Elo ladder).\nFull command list is in the second card below. ⬇️"),
            color=discord.Color.gold(),
        )
        qs.add_field(
            name="🔴 ACL",
            value=("**1.** `cvt create \"ACL S1\" t20 event=acl`\n"
                   "**2.** `cvt add_team \"<team>\" @owner` ×**14** · owners `cvt ss`\n"
                   "**3.** `cvt start` → 91 league matches · `cvt fx` → `cvt play <id>`\n"
                   "**4.** after all 91: mgr `cvt gp` → `cvt br` → Playoffs → **Super Cup** 👑"),
            inline=False,
        )
        qs.add_field(
            name="🟠 CCODI (10 teams · ODI)",
            value=("**1.** `cvt create \"CCODI S1\" odi event=ccodi`\n"
                   "**2.** `cvt add_team \"<team>\" @owner A` — **group A/B required**, 5 per group\n"
                   "**3.** owners `cvt ss` · `cvt start` → double round robin (40 group games)\n"
                   "**4.** top 2 per group → **KO1** (A1 v B1) & **KO2** (A2 v B2) → **Qualifier 1**/**Eliminator** → **Qualifier 2** → Final — all auto-generated"),
            inline=False,
        )
        qs.add_field(
            name="🔁 Double Round Robin",
            value=("**1.** `cvt create \"League S1\" t20 event=double_rr`\n"
                   "**2.** `cvt add_team \"<team>\" @owner` for every team · owners `cvt ss`\n"
                   "**3.** `cvt start` → everyone plays everyone twice, once each way\n"
                   "**4.** after league matches: mgr `cvt generate_knockouts` for Top-4 semis, **or** `cvt gf` for a direct Top-2 Final"),
            inline=False,
        )
        qs.add_field(
            name="🟣 Conquest (open rating ladder)",
            value=("**1.** `cvt start rating` · `cvt add_team \"<team>\" @owner` · owners `cvt ss`\n"
                   "**2.** `cvt start` → ladder live (every team at 1000)\n"
                   "**3.** `cvt challenge \"<team>\"` anytime · `cvt ratings` · beat *stronger* teams to climb\n"
                   "**4.** `cvt trade` · `cvt boost` (spend credits) · mgr `cvt end_league` → Top-4 (≥10 games)"),
            inline=False,
        )
        qs.set_footer(text="At match start: paste your XI (order = batting order, (C) = captain) or ✅ Use Default XI")

        # Card 2: the complete command reference
        ref = discord.Embed(title="📖 Tournament Command Reference  ·  `cvt …`", color=discord.Color.blurple())
        ref.add_field(
            name="🛠️ Setup & squads",
            value=("`create \"<name>\" <format> [event=roundrobin/double_rr/acl/t20wc/ccodi]`\n"
                   "`add_team \"<team>\" @owner [group]` — group A/B for CCODI & T20 WC\n"
                   "`add_manager @user` · `remove_team \"<team>\"`\n"
                   "`submit_squad`/`ss` — owners paste a full squad\n"
                   "`add_player`/`ap` `[@owner] <p1>, <p2>…` — **add player(s)** (pre-start)\n"
                   "`remove_player`/`rmp` `[@owner] <p1>, <p2>…` — drop player(s) (pre-start)\n"
                   "`squad [team|@owner]` — view squad + ratings\n"
                   "`duplicates`/`dupes` — players in 2+ squads · `fill_squads <cap>` — auto-fill under-min\n"
                   "`set_default_xi`/`sdxi` · `default_xi`/`dxi [team]` — save & view a reusable XI\n"
                   "`dev_setup [no]` — [OWNER] fill random squads & auto-start (testing)"),
            inline=False,
        )
        ref.add_field(
            name="▶️ Running matches",
            value=("`start` — begin & generate the schedule\n"
                   "`fixtures`/`fx [team]` — upcoming + results · `next_match`/`nm` — your earliest pending\n"
                   "`play <id>` — owners launch their own, managers any\n"
                   "`play_next`/`pn` — [MGR] next in order · `sim <id>` — [MGR] instant-sim one\n"
                   "`simulate_all`/`simall` — [MGR] sim every remaining match\n"
                   "`cancel_match <id>` (redo) — [MGR] wipe a result to replay\n"
                   "`force_result <id> …` — [MGR] set a result manually\n"
                   "`set_schedule` — [OWNER] custom fixture order · `repair_schedule` (fix_ids) — [MGR] fix dup IDs"),
            inline=False,
        )
        ref.add_field(
            name="🏟️ Stadiums & conditions",
            value=("`stadiums [venue]` — the pool / one venue's stats\n"
                   "`stadium_add \"<name>\"` · `stadium_remove \"<name>\"` · `stadium_clear` — [MGR] edit the venue pool\n"
                   "`reroll_stadiums` — [MGR] reassign venues to upcoming matches\n"
                   "`set_stadium <id> <name|none>` — [MGR] set one match's venue\n"
                   "`set_home_pitch \"<team>\" <pitch>` · `set_home_stadium \"<team>\" <venue>` — [MGR] home ground\n"
                   "`home_stadiums`/`hs` · `homepitch` — list home grounds/pitches\n"
                   "`set_conditions <id> <pitch> [weather]` — [MGR] override a pending match"),
            inline=False,
        )
        ref.add_field(
            name="🟣 Conquest ladder (rating type)",
            value=("`challenge`/`vs \"<team>\"` — play anyone, anytime\n"
                   "`ratings`/`ladder`/`elo` — the Elo ladder\n"
                   "`trade \"<team>\" | mine | theirs` — owners + mgr confirm\n"
                   "`boost \"<player>\" bat|bowl` — spend credits · `credits`/`cr [team]` · `boosts [team]`\n"
                   "`end_league` — [MGR] close the season → Top-4 playoffs"),
            inline=False,
        )
        ref.add_field(
            name="🔥 Knockouts (Managers)",
            value=("`generate_knockouts` — Semis for Round Robin / Double RR / T20 WC\n"
                   "`generate_finals`/`gf` — direct Top-2 Final, no semis (Double RR)\n"
                   "`generate_playoffs`/`gp` — ACL Top-6\n"
                   "`bracket`/`br` — the knockout bracket\n"
                   "*(CCODI semis auto-generate once both groups finish.)*"),
            inline=False,
        )
        ref.add_field(
            name="📊 Stats & standings",
            value=("`standings`/`st` — points table / group tables / Elo ladder · `status`/`sched` · `groups`\n"
                   "`leaderboard`/`lb <cat>` (categories in the footer) · `player_stats`/`ps <player>`\n"
                   "`match_scorecard <id>` — a completed match's image\n"
                   "`summary`/`recap` — the COMPLETE report (run & pin before deleting!)"),
            inline=False,
        )
        ref.add_field(
            name="🎨 Cosmetics · 📮 scorecards & logging",
            value=("`set_team_logo <standings|match> \"<team>\" <emoji|url>` · `set_team_color \"<team>\" <hex>`\n"
                   "`set_scoreboard_logo custom <emoji|url>` / `… default` · `set_theme` — [ADMIN]\n"
                   "`scorecard_channel`/`scc #ch` — auto-post every match image\n"
                   "`post_scorecards`/`psc #ch` — slow-dump ALL scorecards (archive)\n"
                   "`set_log_channel [off]` — [MGR] audit-log every change\n"
                   "`set_injury_channel #ch` · `injuries` (who's out + tier) · `add_injury` · `remove_injury` · `clear_injuries` (heal ALL)"),
            inline=False,
        )
        ref.add_field(
            name="⚙️ Admin (prefix-only)",
            value=("`transfer_team` · `replace_player` · `force_delete`\n"
                   "`award_win`/`walkover <id> <team>` — W only, no stats/NRR\n"
                   "`lock_stats`/`unlock_stats` — freeze player-stat recording\n"
                   "`rebuild_stats` — recompute the leaderboard from the schedule (fixes double-counted stats)\n"
                   "`admin_record_result` · `admin_restore_schedule` · `end_season`"),
            inline=False,
        )
        ref.set_footer(text="leaderboard categories — runs · wickets · sr · bat_avg · econ · bowl_avg · mvp · fours · sixes · fifties · hundreds")
        await ctx.send(embeds=[qs, ref])

    @tournament.command(name="standings", aliases=["st", "table"], help="View the Tournament Points Table & NRR.\nUsage: tournament standings")
    async def t_standings(self, ctx):
        server_id = str(ctx.guild.id)
        tourney = get_server_tournament(server_id)
        if not tourney: return await ctx.send("❌ No tournament exists.")

        # Conquest League: the standings ARE the Elo rating ladder.
        if tourney.get("tournament_type") == "rating":
            from league.rating_league import rating_board_embed
            return await ctx.send(embed=rating_board_embed(tourney))

        # TBECS: branded image per live stage - both group tables during the group
        # stage, the Super 20 table after, the bracket once knockouts exist.
        if tourney.get("tournament_type") == "tbecs":
            from league.tournament_manager import (generate_tbecs_group_table,
                                                   generate_tbecs_super20_table,
                                                   generate_tbecs_bracket, TBECS_SUPER_STAGE)
            try:
                sched = tourney.get("schedule", [])
                if not sched:
                    return await ctx.send("❌ No schedule yet — `cvt start` first.")
                files = []
                if any(m.get("stage") == "knockout" for m in sched):
                    files.append(discord.File(fp=await run_render(generate_tbecs_bracket, tourney), filename="tbecs_bracket.png"))
                    files.append(discord.File(fp=await run_render(generate_tbecs_super20_table, tourney), filename="tbecs_super20.png"))
                elif any(m.get("stage") == TBECS_SUPER_STAGE for m in sched):
                    files.append(discord.File(fp=await run_render(generate_tbecs_super20_table, tourney), filename="tbecs_super20.png"))
                else:
                    for grp in ("A", "B"):
                        files.append(discord.File(fp=await run_render(generate_tbecs_group_table, tourney, grp),
                                                  filename=f"tbecs_group_{grp}.png"))
                return await ctx.send(files=files)
            except Exception as _e:
                print(f"TBECS standings render failed: {_e}")
                return await ctx.send("❌ TBECS standings image failed — check the bot logs.")

        # CCODI: custom points-table image (assets/ccodi_table.png) with logos; the
        # text embed below is the fallback if the render fails.
        if tourney.get("tournament_type") == "ccodi":
            from league.tournament_manager import get_group_standings, generate_ccodi_points_table
            try:
                buf = await run_render(generate_ccodi_points_table, tourney)
                ko = [m for m in tourney.get("schedule", []) if m.get("stage") == "knockout"]
                ko_txt = None
                if ko:
                    kl = []
                    for m in sorted(ko, key=lambda x: x.get("match_id", 0)):
                        r = m.get("result")
                        tail = f" → 🏆 **{r['winner']}**" if r else " *(pending)*"
                        kl.append(f"**{m.get('round')}**: {m['team1']} vs {m['team2']}{tail}")
                    ko_txt = "🔥 **Knockouts**\n" + "\n".join(kl)
                return await ctx.send(content=ko_txt, file=discord.File(fp=buf, filename="ccodi_points_table.png"))
            except Exception as _e:
                print(f"CCODI points table image failed: {_e}")
            e = discord.Embed(title=f"🏏 {tourney['name']} — Standings", color=discord.Color.blue())
            for grp in ("A", "B"):
                st = [(n, d) for n, d in get_group_standings(tourney, "group", grp) if n != "BYE"]
                if not st:
                    continue
                rows = ["```", f"{'':2}{'Team':<16}{'P':>3}{'W':>3}{'L':>3}{'Pts':>4}{'NRR':>7}", "─" * 40]
                for i, (nm, d) in enumerate(st, 1):
                    arrow = "▶ " if i <= 2 else "  "
                    rows.append(f"{arrow}{nm[:14]:<16}{d['P']:>3}{d['W']:>3}{d['L']:>3}{d['Pts']:>4}{d['NRR']:>+7.2f}")
                rows.append("```")
                e.add_field(name=f"Group {grp}", value="\n".join(rows), inline=False)
            ko = [m for m in tourney.get("schedule", []) if m.get("stage") == "knockout"]
            if ko:
                kl = []
                for m in sorted(ko, key=lambda x: x.get("match_id", 0)):
                    r = m.get("result")
                    tail = f" → 🏆 **{r['winner']}**" if r else " *(pending)*"
                    kl.append(f"**{m.get('round')}**: {m['team1']} vs {m['team2']}{tail}")
                e.add_field(name="🔥 Knockouts", value="\n".join(kl), inline=False)
            e.set_footer(text="▶ = reaches the knockouts (top 2 per group → KO1/KO2 → Q1/Eliminator → Q2 → Final)")
            return await ctx.send(embed=e)

        # T20 World Cup standings
        if tourney.get("tournament_type") == "t20_world_cup":
            schedule       = tourney.get("schedule", [])
            super8_matches = [m for m in schedule if m.get("stage") == "super8"]
            ko_matches     = [m for m in schedule if m.get("stage") == "knockout"]

            if not super8_matches and not ko_matches:
                # Group stage only - single image, no navigation needed
                try:
                    buf = await run_render(generate_t20wc_points_table, tourney)
                    return await ctx.send(file=discord.File(fp=buf, filename="points_table.png"))
                except Exception as e:
                    print(f"Points table image failed: {e}")

            # Build available pages
            pages = []
            try:
                s16_buf = await run_render(generate_t20wc_points_table, tourney)
                pages.append(("Group Stage", "points_table.png", s16_buf))
            except Exception as e:
                print(f"Super16 table failed: {e}")
            if super8_matches:
                try:
                    s8_buf = await run_render(generate_t20wc_super8_table, tourney)
                    pages.append(("Super 8", "super8_table.png", s8_buf))
                except Exception as e:
                    print(f"Super8 table failed: {e}")
            if ko_matches:
                try:
                    ko_buf = await run_render(generate_t20wc_knockouts_image, tourney)
                    if ko_buf:
                        pages.append(("Knockouts", "knockouts.png", ko_buf))
                except Exception as e:
                    print(f"Knockouts image failed: {e}")

            if len(pages) >= 2:
                start_idx = len(pages) - 1
                view = T20StandingsView(pages, start_idx=start_idx)
                _, fname, buf = pages[start_idx]
                buf.seek(0)
                return await ctx.send(file=discord.File(fp=buf, filename=fname), view=view)
            elif pages:
                _, fname, buf = pages[0]
                buf.seek(0)
                return await ctx.send(file=discord.File(fp=buf, filename=fname))

            # Both images failed - text embed fallback
            from league.tournament_manager import get_group_standings
            embed = discord.Embed(title=f"🌍 {tourney['name']} — Standings", color=discord.Color.gold())
            for sg in ["A", "B"]:
                st = get_group_standings(tourney, "super8", sg)
                if st:
                    rows = ["```", f"{'':2}{'Team':<20}{'P':>2}{'W':>2}{'L':>2}{'Pts':>4}{'NRR':>8}", "-"*42]
                    for i, (nm, d) in enumerate(st, 1):
                        rows.append(f"{'-> ' if i<=2 else '   '}{nm[:18]:<20}{d['P']:>2}{d['W']:>2}{d['L']:>2}{d['Pts']:>4}{d['NRR']:>+8.2f}")
                    rows.append("```")
                    embed.add_field(name=f"Super 8 - Group {sg}", value="\n".join(rows), inline=True)
            embed.set_footer(text="-> marks teams that advance to the next stage")
            return await ctx.send(embed=embed)

        # Themed points table (ACL: Shield #1 + Top-6 playoff highlights · ICA: top 10)
        _theme = event_theme(tourney)
        if _theme:
            try:
                buf = await run_render(generate_theme_points_table, tourney)
                return await ctx.send(file=discord.File(fp=buf, filename=f"{_theme}_points_table.png"))
            except Exception as e:
                print(f"{_theme.upper()} points table failed, using default: {e}")

        # Custom: per-stage/group text tables with the configured qualifying cutoffs.
        if tourney.get("tournament_type") == "custom":
            embed = build_custom_standings_message(tourney)
            if not embed:
                return await ctx.send("No matches have been completed yet.")
            return await ctx.send(embed=embed)

        # Everything else (Round Robin / Double RR / IPL): the shared points-table
        # image, delivered inside an embed titled with the tournament name.
        embed = build_standings_message(tourney)
        if not embed:
            return await ctx.send("No matches have been completed yet.")
        await ctx.send(embed=embed)
