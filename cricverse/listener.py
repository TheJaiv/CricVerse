"""Chat input listener."""
import discord
from core.subscription_manager import get_all_players, get_custom_team
from cricverse.state import active_setups, bot
from cricverse.guards import _channel_has_activity, _touch_channel
from cricverse.models.match import TEAMS_DATA, _db_rated
from cricverse.views.setup import (
    Team1VerifyView, Team2VerifyView, _has_wk, _saved_team_lineup, ask_team2_name,
    format_xi_display, parse_pasted_roster, proceed_to_conditions,
)



# The Listener connecting Chat inputs to the State Machine

@bot.event
async def on_message(message: discord.Message):
    if message.author.bot: return

    if _channel_has_activity(message.channel.id):   # draft picks / typed team names keep it alive
        _touch_channel(message.channel.id)

    content = message.content
    if content.startswith("cvt "):
        message.content = "cv tournament " + content[4:]
    elif content.startswith("cv t "):
        message.content = "cv tournament " + content[5:]
    elif content.startswith("cvd "):
        message.content = "cv draft " + content[4:]
    elif content.strip() == "cvd":
        message.content = "cv draft"

    channel_id = message.channel.id
    if channel_id not in active_setups:
        return await bot.process_commands(message)

    stage, state = active_setups[channel_id]

    if stage == "awaiting_team1_name":
        if message.author.id != state.p1_id: return
        state.t1_name = message.content.strip()[:30]
        del active_setups[channel_id]
        await message.channel.send(f"✅ Team 1 name set: **{state.t1_name}**")
        await ask_team2_name(message.channel, state)

    elif stage == "awaiting_team1_xi":
        if message.author.id != state.p1_id: return
        
        req_length = 11
        typed = message.content.strip()
        _ct = get_custom_team(typed)
        cap_name, cap_err, cap_low = None, None, False
        if typed.lower() == "default":
            players = _db_rated(TEAMS_DATA["Team 1"]["players"])
            if state.impact_player:
                state.t1_subs = _db_rated([{"name": "Faf du Plessis", "bat": 85, "bowl": 10, "archetype": "Aggressor", "role": "Batter"}, {"name": "Lockie Ferguson", "bat": 10, "bowl": 85, "archetype": "Standard", "role": "Bowler_Pace"}])
            else:
                state.t1_subs = []
            missing = []
        elif _ct:
            players, _impact, missing, _ = _saved_team_lineup(_ct)
            # Impact subs only matter in impact-mode matches; ignored otherwise.
            state.t1_subs = _impact if state.impact_player else []
        else:
            db = get_all_players()
            parsed_players, missing, cap_name, cap_err, cap_low = parse_pasted_roster(message.content, db)
            players = parsed_players[:11]
            state.t1_subs = parsed_players[11:16] if state.impact_player else []

        if missing or len(players) < req_length:
            err = f"❌ **Roster Validation Failed ({len(players)}/{req_length} Found)**\n\n"
            if players: err += f"✅ **Accepted:** {', '.join([p['name'] for p in players])}\n"
            if missing: err += f"❌ **Missing from DB:** {', '.join(missing)}\n\n"
            err += f"Please check spellings or add missing players to your CSV, then type your full list again."
            return await message.channel.send(err)
        if cap_err == "multiple":
            return await message.channel.send("❌ **Invalid — more than one captain marked.**\nPut `(C)` after exactly **one** player, then type your XI again.")
        if not _has_wk(players):
            return await message.channel.send("❌ **Invalid XI — no Wicket-Keeper.**\nEvery team must include at least one keeper (a `WK`-role player). Add a wicket-keeper, then type your full XI again.")

        # A captain marked with '(C)' must be one of the XI; otherwise we'll prompt for it.
        state.t1_captain = cap_name if (cap_name and cap_name in {p["name"] for p in players}) else None

        del active_setups[channel_id]
        xi_text = format_xi_display(players)
        if state.impact_player and state.t1_subs:
            xi_text += "\n\n**Impact Subs:**\n" + format_xi_display(state.t1_subs)
        cap_line = ""
        if state.t1_captain:
            cap_line = f"\n\n🧢 **Captain (from your list):** {state.t1_captain}"
            if cap_low:
                cap_line += "\n-# Noted `(c)` — the documented marker is uppercase `(C)`."
        await message.channel.send(f"📋 **{state.t1_name} XI** Verified:\n{xi_text}{cap_line}\n\nIs this correct?", view=Team1VerifyView(state, message.channel, players))

    elif stage == "awaiting_team2_name":
        target_id = state.p2_id if state.p2_id else state.p1_id
        if message.author.id != target_id: return
        state.t2_name = message.content.strip()[:30]
        del active_setups[channel_id]
        await message.channel.send(f"✅ Team 2 name set: **{state.t2_name}**")
        
        if state.p2_id is None and not getattr(state, 'sim_only', False):
            state.t2_roster = _db_rated(TEAMS_DATA["Team 2"]["players"])
            if getattr(state, "impact_player", False):
                state.t2_subs = _db_rated([{"name": "Devon Conway", "bat": 85, "bowl": 10, "archetype": "Aggressor", "role": "Batter"}, {"name": "Anrich Nortje", "bat": 10, "bowl": 85, "archetype": "Standard", "role": "Bowler_Pace"}])
            else:
                state.t2_subs = []
            await message.channel.send(f"🤖 AI team **{state.t2_name}** will use the built-in roster.")
            await proceed_to_conditions(message.channel, state)
        else:
            await proceed_to_conditions(message.channel, state)

    elif stage == "awaiting_team2_xi":
        target_id = state.p2_id if state.p2_id else state.p1_id
        if message.author.id != target_id: return
        
        req_length = 11
        typed = message.content.strip()
        _ct = get_custom_team(typed)
        cap_name, cap_err, cap_low = None, None, False
        if typed.lower() == "default":
            players = _db_rated(TEAMS_DATA["Team 2"]["players"])
            if state.impact_player:
                state.t2_subs = _db_rated([{"name": "Devon Conway", "bat": 85, "bowl": 10, "archetype": "Aggressor", "role": "Batter"}, {"name": "Anrich Nortje", "bat": 10, "bowl": 85, "archetype": "Standard", "role": "Bowler_Pace"}])
            else:
                state.t2_subs = []
            missing = []
        elif _ct:
            players, _impact, missing, _ = _saved_team_lineup(_ct)
            # Impact subs only matter in impact-mode matches; ignored otherwise.
            state.t2_subs = _impact if state.impact_player else []
        else:
            db = get_all_players()
            parsed_players, missing, cap_name, cap_err, cap_low = parse_pasted_roster(message.content, db)
            players = parsed_players[:11]
            state.t2_subs = parsed_players[11:16] if state.impact_player else []

        if missing or len(players) < req_length:
            err = f"❌ **Roster Validation Failed ({len(players)}/{req_length} Found)**\n\n"
            if players: err += f"✅ **Accepted:** {', '.join([p['name'] for p in players])}\n"
            if missing: err += f"❌ **Missing from DB:** {', '.join(missing)}\n\n"
            err += f"Please check spellings or add missing players to your CSV, then type your full list again."
            return await message.channel.send(err)
        if cap_err == "multiple":
            return await message.channel.send("❌ **Invalid — more than one captain marked.**\nPut `(C)` after exactly **one** player, then type your XI again.")
        if not _has_wk(players):
            return await message.channel.send("❌ **Invalid XI — no Wicket-Keeper.**\nEvery team must include at least one keeper (a `WK`-role player). Add a wicket-keeper, then type your full XI again.")

        # A captain marked with '(C)' must be one of the XI; otherwise we'll prompt for it.
        state.t2_captain = cap_name if (cap_name and cap_name in {p["name"] for p in players}) else None

        del active_setups[channel_id]
        xi_text = format_xi_display(players)
        if state.impact_player and state.t2_subs:
            xi_text += "\n\n**Impact Subs:**\n" + format_xi_display(state.t2_subs)
        cap_line = ""
        if state.t2_captain:
            cap_line = f"\n\n🧢 **Captain (from your list):** {state.t2_captain}"
            if cap_low:
                cap_line += "\n-# Noted `(c)` — the documented marker is uppercase `(C)`."
        await message.channel.send(f"📋 **{state.t2_name} XI** Verified:\n{xi_text}{cap_line}\n\nIs this correct?", view=Team2VerifyView(state, message.channel, players))

    await bot.process_commands(message)
