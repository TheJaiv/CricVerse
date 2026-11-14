"""Shared helpers of the prefix-command cogs (the non-command part of the old PrefixCog)."""
import discord
from discord.ext import commands
import random
import re
import asyncio
import os
import time
from league.tournament_manager import (
    get_server_tournament, save_tournament, assign_tournament_conditions, canonical_pitch,
    generate_round_robin_schedule, generate_ipl_schedule,
)
from league.custom_tournament import (
    custom_start_error, custom_generate_first_stage, custom_config_summary_lines,
)
from league.rating_league import RATING_CONFIG
from core.subscription_manager import (
    get_auth_admins, get_all_players, get_tier_status, apply_server_overrides,
)
from league import draft_mode as dm
from core import global_stats as gstats
from core import conditions_stats as cstats
from core.owners import OWNER_IDS
from cricverse.access import CM, _CAREER_OK
from cricverse.state import active_drafts, draft_players, draft_tasks, setup_states
from cricverse.dummy import (
    _DUMMY_RUN, _dummy_embed, _simulate_dummy_match, _simulate_dummy_test_match,
)
from cricverse.views.setup import MatchSetupState, ask_pitch_and_weather, parse_pasted_roster
from cricverse.players import _player_overall
from cricverse.admin_db import log_db_update
from cricverse.owner import DraftModeView, _AI_TEAM_NAMES
from core.render_pool import run_render

class PrefixCogBase(commands.Cog):

    async def _draft_get_pick(self, channel, uid, uname, question, pool, taken, ri, tag, base_pool, mode):
        """Collect one human pick: 3 tries, then a 78-OVR net filler for the slot."""
        mode_label = dm.TIER_LABELS.get(mode, mode.title())
        for attempt in range(3):
            left = 3 - attempt
            await channel.send(f"<@{uid}> — type a player's name  *({left} {'try' if left == 1 else 'tries'} left)*")
            def check(m):
                return (m.author.id == uid and m.channel.id == channel.id and m.content.strip()
                        and not m.content.lower().startswith("cv"))   # let cv-commands (endmatch) through
            try:
                msg = await self.bot.wait_for("message", timeout=60.0, check=check)
            except asyncio.TimeoutError:
                await channel.send("⏳ **Time up.**")
                break
            player, reason = dm.verify_answer(msg.content, question, pool, taken, full_pool=base_pool, ovr_of=_player_overall)
            if reason == "ok":
                await channel.send(f"✅ **{player['name']}** → **{uname}**")
                return player
            if reason == "unknown":
                await channel.send("❌ Player not found — check the spelling.")
            elif reason == "ambiguous":
                cands = dm.resolve_candidates(msg.content, pool)
                await channel.send("❓ Too many matches — be more specific: " + ", ".join(cands))
            elif reason == "taken":
                await channel.send("❌ Already drafted — pick someone else.")
            elif reason == "wrong_type":
                await channel.send(f"❌ That player doesn't fit **{question['q']}** — try again.")
            elif reason == "out_of_tier":
                tier = dm.player_tier(_player_overall(player))
                tier_one = {"Legends": "Legend", "Greats": "Great", "Youngsters": "Youngster"}.get(tier, tier)
                await channel.send(f"🚫 **{player['name']}** is a **{tier_one}** — this draft only allows the **{mode_label}** pool. Pick a {mode_label} player.")
        filler = dm.make_filler(ri, tag)
        await channel.send(f"🪹 No valid pick — **{uname}** gets a net player: **{filler['name']}**.")
        return filler

    async def _ask_team_name(self, channel, uid, default):
        await channel.send(f"<@{uid}> — type your **team name**  *(or `skip` for “{default}”)*")
        def check(m):
            return m.author.id == uid and m.channel.id == channel.id and m.content.strip()
        try:
            msg = await self.bot.wait_for("message", timeout=60.0, check=check)
            name = msg.content.strip()
            return default if name.lower() == "skip" else name[:28]
        except asyncio.TimeoutError:
            return default

    async def _run_draft(self, ctx, host, opponent):
        channel = ctx.channel
        active_drafts.add(channel.id)
        draft_tasks[channel.id] = asyncio.current_task()
        draft_players[channel.id] = (host.id, None if opponent is None else opponent.id)
        try:
            base_pool = apply_server_overrides(get_all_players(), str(ctx.guild.id))
            if len(base_pool) < 60:
                return await ctx.send("❌ Not enough players in the database to draft.")
            vs_ai = opponent is None
            host_name = host.display_name
            opp_name = "AI" if vs_ai else opponent.display_name

            # 1) Host picks the player pool (OVR caps are backend-only - never shown).
            mv = DraftModeView(host.id)
            await channel.send(
                f"🎚️ **{host_name}, choose the player pool:**\n"
                f"👑 **Legends** — everyone, all-time greats included\n"
                f"⭐ **Greats** — top stars only (the handful of all-time untouchables are out)\n"
                f"🌱 **Youngsters** — emerging & squad players only (no superstars)",
                view=mv,
            )
            await mv.wait()
            mode = mv.mode or "legends"
            pool = dm.filter_pool(base_pool, mode, _player_overall)

            # 2) Team names.
            host_team = await self._ask_team_name(channel, host.id, f"{host_name}'s XI")
            opp_team = random.choice(_AI_TEAM_NAMES) if vs_ai else await self._ask_team_name(channel, opponent.id, f"{opp_name}'s XI")

            host_first = random.random() < 0.5
            first_team = host_team if host_first else opp_team
            await channel.send(
                f"🎲 **DRAFT — {host_team} vs {opp_team}**\n"
                f"🪙 Toss won by **{first_team}** — they answer first each round.\n"
                f"📋 **{dm.NUM_ROUNDS} rounds**, same question both answer · pick by **typing a player's name** · "
                f"**pure cricket knowledge** — build a balanced XI!"
            )

            taken, host_xi, opp_xi = set(), [], []
            for ri in range(dm.NUM_ROUNDS):
                q = dm.pick_question(ri)
                await channel.send(f"━━━━━━━━━━━━━━━\n**Round {ri+1}/{dm.NUM_ROUNDS} · {dm.slot_label(ri)}**\n🎯 Name **{q['q']}**")
                order = ["host", "opp"] if host_first else ["opp", "host"]
                for who in order:
                    if who == "host":
                        pick = await self._draft_get_pick(channel, host.id, host_team, q, pool, taken, ri, f"H{ri+1}", base_pool, mode)
                        host_xi.append(pick); taken.add(pick["name"])
                    elif vs_ai:
                        pick = dm.ai_pick(pool, taken, q, _player_overall) or dm.make_filler(ri, f"AI{ri+1}")
                        await channel.send(f"🤖 **{opp_team}** picks **{pick['name']}**.")
                        opp_xi.append(pick); taken.add(pick["name"])
                    else:
                        pick = await self._draft_get_pick(channel, opponent.id, opp_team, q, pool, taken, ri, f"O{ri+1}", base_pool, mode)
                        opp_xi.append(pick); taken.add(pick["name"])

            await channel.send(
                "✅ **Draft complete!**\n\n"
                f"**{host_team}**\n" + "\n".join(f"`{i+1:>2}.` {p['name']}" for i, p in enumerate(host_xi)) +
                f"\n\n**{opp_team}**\n" + "\n".join(f"`{i+1:>2}.` {p['name']}" for i, p in enumerate(opp_xi)) +
                "\n\n🏏 Now play it out — same as a normal match. Pick conditions below…"
            )

            # Hand off to the EXACT normal-match flow from the point both XIs are set.
            state = MatchSetupState(host, (None if vs_ai else opponent), host.id, (None if vs_ai else opponent.id))
            state.format_overs = 20
            state.t1_name = host_team[:28]
            state.t2_name = opp_team[:28]
            state.t1_roster = host_xi
            state.t2_roster = opp_xi
            state.home_team_id = host.id
            state.is_draft = True
            state.draft_host_id = host.id
            state.draft_host_name = host_name        # PERSON name -> leaderboard
            state.draft_opp_id = (None if vs_ai else opponent.id)
            state.draft_opp_name = opp_name          # PERSON name -> leaderboard
            active_drafts.discard(channel.id)
            # Pick phase done - hand the cancellation baton to the setup flow so endmatch
            # still works while choosing pitch/weather for the drafted match.
            setup_states[channel.id] = state
            await ask_pitch_and_weather(channel, state)
        except asyncio.CancelledError:
            try:
                await channel.send("🛑 **Draft ended.** Use `cv draft` to start a new one.")
            except Exception:
                pass
            return
        except Exception as e:
            print(f"draft error: {e}")
            await channel.send(f"❌ Draft error: {e}")
        finally:
            active_drafts.discard(channel.id)
            draft_tasks.pop(channel.id, None)
            draft_players.pop(channel.id, None)

    # Custom saved teams (server-shared XI presets)
    async def _log_team_action(self, ctx, action, team_name, players, impact):
        """Log saveteam/editteam to the global player-database update channel (teams are global)."""
        try:
            xi = "\n".join(f"{i}. {p['name']}" for i, p in enumerate(players, 1)) or "—"
            details = f"Playing XI ({len(players)}):\n{xi}"
            if impact:
                details += f"\n\nImpact ({len(impact)}): " + ", ".join(p["name"] for p in impact)
            details += f"\n\nBy {ctx.author}"
            await log_db_update(f"Team {action}", team_name, ctx.author, details)
        except Exception as _e:
            print(f"Team action log send failed: {_e}")

    @staticmethod
    def _team_admin(ctx):
        """Saving/editing/deleting teams: server admins, auth admins, or Server Pro users.
        Anyone can still view & use saved teams."""
        try:
            if (ctx.author.id in OWNER_IDS
                    or (ctx.guild and ctx.author.guild_permissions.administrator)
                    or str(ctx.author.id) in get_auth_admins()):
                return True
            # Server Pro tier users may also manage saved teams.
            sid = str(ctx.guild.id) if ctx.guild else ""
            return get_tier_status(str(ctx.author.id), sid)[0] == "Server Pro"
        except Exception:
            return False

    async def _roster_collect(self, ctx, prompt, cap, min_n, label):
        """Paste -> smart-resolve (same fuzzy matcher as the match-XI flow) -> confirm
        (Yes / re-enter), looping until confirmed. Returns the player dicts or None on
        timeout. Shared by `cv bestxi` and `cv bestpitch`."""
        db = get_all_players()

        def check(m):
            return (m.author.id == ctx.author.id and m.channel.id == ctx.channel.id
                    and m.content.strip())

        async def confirm(players):
            listing = "\n".join(
                f"`{i:>2}.` {p['name']} · {p['bat']}/{p['bowl']}"
                + (" · 🚫L" if p.get("avoid_bowl") else "")
                for i, p in enumerate(players, 1))

            class _Confirm(discord.ui.View):
                def __init__(self):
                    super().__init__(timeout=120)
                    self.ok = None

                async def interaction_check(self, it):
                    if it.user.id != ctx.author.id:
                        await it.response.send_message("Not your panel.", ephemeral=True)
                        return False
                    return True

                @discord.ui.button(label="Yes, correct", style=discord.ButtonStyle.success, emoji="✅")
                async def yes(self, it, btn):
                    self.ok = True
                    await it.response.defer()
                    self.stop()

                @discord.ui.button(label="No, re-enter", style=discord.ButtonStyle.danger, emoji="✏️")
                async def no(self, it, btn):
                    self.ok = False
                    await it.response.defer()
                    self.stop()

            v = _Confirm()
            m = await ctx.send(f"**{label}** — {len(players)} players:\n{listing}\n\n"
                               f"Is this correct?", view=v)
            await v.wait()
            await m.edit(view=None)
            return v.ok

        while True:
            await ctx.send(prompt)
            try:
                m = await self.bot.wait_for("message", timeout=180.0, check=check)
            except asyncio.TimeoutError:
                return None
            found, missing, *_ = parse_pasted_roster(m.content, db, max_lines=cap)
            if missing or len(found) < min_n:
                e = f"❌ Need **≥{min_n} valid players** ({len(found)} found)."
                if missing:
                    e += f"\nNot in DB: {', '.join(missing)}"
                await m.reply(e + "\nLet's try again.")
                continue
            ok = await confirm(found)
            if ok is None:
                return None
            if ok:
                return found
            # 'No' -> loop and re-paste

    async def _optimize_in_subprocess(self, fn_name, *args, on_progress=None,
                                      proc_box=None):
        """Run a tools.lineup_optimizer entry point in its OWN process and return
        its result. The optimizer seeds the global `random` module for repeatable
        results, and that state is process-wide: run via asyncio.to_thread, any
        other bot activity touching random.* mid-run shifts the stream and the
        same command gives a different XI each time.
        `on_progress` (async, int 0..100) receives the worker's progress lines;
        `proc_box` (a dict) exposes the process under "proc" so a cancel button
        can kill it. The worker gets its own session so a cancel can take its
        multiprocessing children down with it (killpg)."""
        import pickle
        import sys
        worker = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                              "tools", "optimizer_worker.py")
        proc = await asyncio.create_subprocess_exec(
            sys.executable, worker,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE, start_new_session=True)
        if proc_box is not None:
            proc_box["proc"] = proc
        err_tail = []

        async def _pump_stderr():
            while True:
                line = await proc.stderr.readline()
                if not line:
                    return
                s = line.decode(errors="replace").strip()
                if s.startswith("P ") and on_progress:
                    try:
                        await on_progress(int(s[2:]))
                    except Exception:
                        pass
                elif s:
                    err_tail.append(s)

        pump = asyncio.create_task(_pump_stderr())
        proc.stdin.write(pickle.dumps((fn_name, args)))
        await proc.stdin.drain()
        proc.stdin.close()
        out = await proc.stdout.read()
        await proc.wait()
        await pump
        if proc.returncode != 0 or not out:
            raise RuntimeError("optimizer worker failed: "
                               + (" · ".join(err_tail)[-400:] or
                                  f"exit code {proc.returncode}"))
        ok, payload = pickle.loads(out)
        if not ok:
            raise RuntimeError(payload)
        return payload

    async def _dummy_worker(self, msg, buckets, pitches, weathers, total, rng, mode, fmt):
        from league import dummy_run as dr
        play_counts = {}
        featured, combos = _DUMMY_RUN["featured"], _DUMMY_RUN["combos"]
        fast = (mode == "fast")
        pw_batch = {}
        # Formats this run deals out, round-robin by match index (a single-format run is
        # a one-entry cycle).
        cycle = {"t20": ("t20",), "odi": ("odi",), "test": ("test",),
                 "both": ("t20", "odi"), "all": ("t20", "odi", "test")}[fmt]
        # Per-format condition counter: each format walks its own pitch=s%17 / weather=s%10
        # cycle, so a mixed run still covers every combo IN EACH format (a shared global
        # index would only hit every 2nd/3rd weather slot per format).
        seq = {f: 0 for f in cycle}
        # fast: bigger batches + deferred GS save + one bulk PW write per batch, so a
        # few-thousand-match run costs a handful of Mongo round-trips, not thousands.
        CHUNK = 250 if fast else 25
        if "test" in cycle:
            # A 5-day Test is ~10x the balls of a T20 (~100/s vs ~1000/s), so shrink the
            # batch to keep each to_thread hop - and therefore progress edits and `stop` -
            # around a second.
            CHUNK = 100 if fast else 10

        def _format_for(idx):
            return cycle[idx % len(cycle)]

        done, error, last_edit = 0, None, 0.0
        if fast:
            gstats.set_defer_save(True)
        try:
            while done < total and not _DUMMY_RUN["cancel"]:
                count = min(CHUNK, total - done)
                start = done

                def run_chunk():
                    for k in range(count):
                        idx = start + k
                        fkey = _format_for(idx)
                        s = seq[fkey]
                        pitch = pitches[s % len(pitches)]
                        weather = weathers[s % len(weathers)]
                        seq[fkey] = s + 1
                        a, b, _sa, _sb = dr.draft_match(buckets, play_counts, rng)
                        if fkey == "test":
                            m = _simulate_dummy_test_match(a, b, pitch, weather, idx, rng)
                            gs_record, pw_record = gstats.record_test_match, cstats.record_test_match
                        else:
                            m = _simulate_dummy_match(a, b, pitch, weather, idx, rng,
                                                      20 if fkey == "t20" else 50)
                            gs_record, pw_record = (gstats.record_limited_overs_match,
                                                    cstats.record_limited_overs_match)
                        # Record (deferred inside the match, so we own it here).
                        try:
                            gs_record(m)                            # aggregates; disk write deferred if fast
                        except Exception as _ge:
                            print(f"[dummyrun] GS record failed: {_ge}")
                        try:
                            if fast:
                                cstats.accumulate(m, pw_batch)      # in-memory; flushed per batch
                            else:
                                pw_record(m)                        # per-match Mongo upsert
                        except Exception as _ce:
                            print(f"[dummyrun] PW record failed: {_ce}")
                        combos.add((pitch, weather, fkey))
                        featured.update(p["name"] for p in a)
                        featured.update(p["name"] for p in b)
                    if fast:
                        gstats.flush()                # one GS disk write per batch
                        cstats.flush_batch(pw_batch)  # one bulk PW round-trip per batch

                await asyncio.to_thread(run_chunk)
                done += count
                _DUMMY_RUN["done"] = done
                now = time.time()
                if now - last_edit >= 1.5:             # throttle edits so Discord won't 429
                    last_edit = now
                    try:
                        await msg.edit(embed=_dummy_embed("running"))
                    except Exception:
                        pass
        except Exception as e:
            error = e
            print(f"[dummyrun] aborted: {e}")
        finally:
            if fast:
                # Persist anything left (cancel mid-batch, or a batch that didn't flush).
                try:
                    await asyncio.to_thread(cstats.flush_batch, pw_batch)
                except Exception as _fe:
                    print(f"[dummyrun] PW final flush failed: {_fe}")
                gstats.set_defer_save(False)
                try:
                    gstats.flush()
                except Exception as _fe:
                    print(f"[dummyrun] GS final flush failed: {_fe}")
            _DUMMY_RUN["active"] = False
            state = "error" if error else ("cancelled" if _DUMMY_RUN.get("cancel") else "done")
            try:
                await msg.edit(embed=_dummy_embed(state, error))
                if state in ("done", "cancelled"):
                    await msg.reply(f"✅ Dummy run {state} — **{done:,}** matches folded into GS + PW.")
            except Exception:
                pass

    # ===================== CAREER SEASONS & CLUBS (Phase 4) =====================
    def _career_or_none(self, ctx):
        return CM.get_career(ctx.author.id) if _CAREER_OK else None


    # Tournament helpers
    def _is_tourney_mgr(self, ctx, tourney):
        """True if the caller may act as a tournament manager."""
        return ((ctx.author.id in OWNER_IDS)
                or ctx.author.guild_permissions.administrator
                or (str(ctx.author.id) in (tourney or {}).get("managers", [])))

    def _team_by_ref(self, ctx, tourney, team_name):
        """Resolve a team by @owner mention (preferred) or by name - so anywhere a
        <team_name> is accepted you can ping the owner instead. Returns team or None."""
        if ctx.message.mentions:
            oid = str(ctx.message.mentions[0].id)
            return next((t for t in tourney["teams"] if t.get("owner_id") == oid), None)
        if team_name:
            nm = re.sub(r"<@!?\d+>", "", team_name).strip()
            return next((t for t in tourney["teams"] if t["name"].lower() == nm.lower()), None)
        return None

    def _resolve_squad_target(self, ctx, tourney, args):
        """For owner/manager squad-edit commands, decide which team is being edited.
        - Ping an @owner -> that owner's team (caller must be that owner or a manager).
        - No mention -> the caller's own team.
        Returns (team, cleaned_args, error_msg); on error team is None and error_msg is set."""
        if ctx.message.mentions:
            owner = ctx.message.mentions[0]
            oid = str(owner.id)
            team = next((t for t in tourney["teams"] if t.get("owner_id") == oid), None)
            if not team:
                return None, args, f"❌ {owner.mention} does not own a team in this tournament."
            if oid != str(ctx.author.id) and not self._is_tourney_mgr(ctx, tourney):
                return None, args, "❌ Only managers can edit another team's squad."
            return team, re.sub(r"<@!?\d+>", "", args).strip(), None
        team = next((t for t in tourney["teams"] if t.get("owner_id") == str(ctx.author.id)), None)
        if not team:
            return None, args, "❌ You do not own a team. Managers: ping the team's `@owner` to target it."
        return team, args.strip(), None

    # Read-only tournament subcommands that should NOT be audit-logged.
    _TLOG_SKIP = {
        "squad", "status", "groups", "fixtures", "bracket", "homepitch", "stadiums",
        "leaderboard", "player_stats", "help_guide", "standings", "match_scorecard",
        "next_match", "help",
    }

    async def cog_after_invoke(self, ctx):
        """Audit-log every tournament-mutating command into the configured log channel."""
        try:
            cmd = ctx.command
            if not cmd or not cmd.parent or cmd.parent.name != "tournament":
                return
            if cmd.name in self._TLOG_SKIP or not ctx.guild:
                return
            tourney = get_server_tournament(str(ctx.guild.id))
            if not tourney:
                return
            ch_id = tourney.get("log_channel")
            if not ch_id:
                return
            ch = self.bot.get_channel(int(ch_id))
            if ch is None:
                return
            content = (ctx.message.content or "")[:900]
            embed = discord.Embed(
                description=(f"**Command:** `cvt {cmd.name}`\n"
                             f"**By:** {ctx.author.mention} in {ctx.channel.mention}\n"
                             f"```\n{content}\n```"),
                color=discord.Color.blurple(),
                timestamp=discord.utils.utcnow(),
            )
            embed.set_author(name=str(ctx.author), icon_url=ctx.author.display_avatar.url)
            await ch.send(embed=embed)
        except Exception:
            pass

    def _validate_startable(self, tourney):
        """Return an error string if the tournament can't start yet, else None."""
        min_s = tourney.get("min_squad", 11)
        t_type = tourney.get("tournament_type", "round_robin")
        if t_type == "t20_world_cup":
            for grp in ["A", "B", "C", "D"]:
                if len([t for t in tourney["teams"] if t.get("group") == grp]) != 4:
                    return f"❌ Group **{grp}** needs exactly 4 teams."
        elif t_type == "ccodi":
            for grp in ["A", "B"]:
                n = len([t for t in tourney["teams"] if t.get("group") == grp])
                if n != 5:
                    return f"❌ **CCODI:** Group **{grp}** needs exactly 5 teams (currently {n})."
        elif t_type == "ipl":
            if len(tourney["teams"]) != 10:
                return f"❌ **IPL requires exactly 10 teams** (currently {len(tourney['teams'])})."
        elif t_type == "acl":
            if len(tourney["teams"]) != 14:
                return f"❌ **ACL requires exactly 14 teams** (currently {len(tourney['teams'])})."
        elif t_type == "tbecs":
            from league.tbecs_manager import TBECS_CONFIG as _TBC
            n_add = sum(1 for t in tourney["teams"] if not t.get("goat"))
            if n_add != _TBC["addable_teams"]:
                return (f"❌ **TBECS requires exactly {_TBC['addable_teams']} addable teams** "
                        f"(currently {n_add}) — plus the 2 pre-seeded GOAT XIs.")
        elif t_type == "custom":
            err = custom_start_error(tourney)
            if err:
                return err
        elif t_type == "rating":
            if len(tourney["teams"]) < RATING_CONFIG["playoff_teams"]:
                return f"❌ **{RATING_CONFIG['short_name']} needs at least {RATING_CONFIG['playoff_teams']} teams** (currently {len(tourney['teams'])})."
        else:
            if len(tourney["teams"]) < 2:
                return "❌ Need at least 2 teams."
        for t in tourney["teams"]:
            if len(t.get("squad", [])) < min_s:
                return f"❌ Team **{t['name']}** does not have a valid squad yet."
        # Linked stadiums: every team needs a home ground (which carries its fixed pitch).
        if tourney.get("stadium_mode") == "linked":
            missing = [t["name"] for t in tourney["teams"]
                       if not t.get("home_stadium") or not canonical_pitch(t.get("home_pitch"))]
            if missing:
                _shown = ", ".join(f"**{m}**" for m in missing[:15]) + (f" … +{len(missing) - 15} more" if len(missing) > 15 else "")
                _hint = ("\n🎲 Or fill everyone left at once: `cvt tbecs_assign_homes`." if t_type == "tbecs" else "")
                return ("❌ **Linked stadiums:** every team needs a home ground with its fixed pitch before starting.\n"
                        "Missing: " + _shown +
                        "\nUse `cvt set_home_stadium \"<team>\" <stadium name> <pitch>` · `cvt home_stadiums` to review." + _hint)
        # Home-pitch mode: every team must have a home pitch set before starting.
        elif tourney.get("conditions_mode") == "home":
            missing = [t["name"] for t in tourney["teams"] if not canonical_pitch(t.get("home_pitch"))]
            if missing:
                return ("❌ **Home-Pitch mode:** set a home pitch for every team before starting.\n"
                        "Missing: " + ", ".join(f"**{m}**" for m in missing) +
                        "\nUse `cvt set_home_pitch \"<team>\" <pitch>` · `cvt homepitch` to review.")
        return None

    async def _generate_and_start(self, channel, tourney):
        """Generate the schedule for the tournament type, assign conditions per the chosen
        mode, mark active, and announce. Conditions mode must already be set on `tourney`."""
        t_type = tourney.get("tournament_type", "round_robin")

        # Conquest League: no schedule - open play. Just go live.
        if t_type == "rating":
            tourney["status"] = "active"
            tourney["current_match_idx"] = 0
            save_tournament(tourney)
            n = len(tourney["teams"])
            return await channel.send(
                f"🟣 **{tourney['name']} IS LIVE!** — {n} teams on the ladder, all at **{RATING_CONFIG['base_rating']}**.\n"
                f"⚔️ Owners: `cvt challenge \"<team>\"` to play anyone available · `cvt ratings` for the live ladder.\n"
                f"📈 Beat higher-rated teams to climb fast; farming weak teams is pointless. Play ≥{RATING_CONFIG['min_games_qualify']} games to qualify.\n"
                f"💪 Weak squads earn more **credits** — spend them on `cvt boost`. Deal via `cvt trade`.\n"
                f"🏆 When you're ready to finish, a manager runs `cvt end_league` → Top-{RATING_CONFIG['playoff_teams']} playoffs."
            )

        # Custom: stage-1 fixtures straight from the wizard config; later stages
        # and the playoff bracket generate themselves as results come in.
        if t_type == "custom":
            err = custom_generate_first_stage(tourney)
            if err:
                return await channel.send(err)
            tourney["status"] = "active"
            tourney["current_match_idx"] = 0
            assign_tournament_conditions(tourney)
            save_tournament(tourney)
            cfg = tourney["custom_config"]
            groups = tourney.get("custom_groups", {}).get("group", {})
            groups_txt = ("\n".join(f"**Group {g}:** {' · '.join(ts)}" for g, ts in sorted(groups.items()))
                          if len(groups) > 1 else "")
            summary = "\n".join(custom_config_summary_lines(cfg, include_seeds=False))
            n_s1 = len(tourney["schedule"])
            return await channel.send(
                f"🏆 **TOURNAMENT STARTED: {tourney['name']}!** — Custom Format\n"
                + (groups_txt + "\n" if groups_txt else "")
                + f"Generated **{n_s1} stage-1 matches**{self._cond_note(tourney)}.\n"
                + f"{summary}\n"
                + "Later stages & playoffs generate automatically as results come in. "
                  "`cv tournament status` for fixtures · `cv tournament standings` for the tables."
            )

        if t_type == "tbecs":
            from league.tbecs_manager import (tbecs_split_groups, tbecs_generate_group_stage,
                                              tbecs_fill_default_identity, tbecs_refresh_goat_teams,
                                              TBECS_CONFIG as _TBC)
            # Heal GOAT squads saved under an older roster (e.g. 11 before the bench).
            tbecs_refresh_goat_teams(tourney)
            err = tbecs_split_groups(tourney)
            if err:
                return await channel.send(err)
            # Teams that never submitted a colour/logo get distinct defaults now, so
            # every scorecard/table/bracket renders complete from match one.
            # On the loop, not the render pool: it adds keys to the cached tournament,
            # which a save elsewhere deep-copies on the loop (and it takes ~40 ms).
            n_col, n_logo = tbecs_fill_default_identity(tourney)
            tbecs_generate_group_stage(tourney)
            tourney["status"] = "active"
            tourney["current_match_idx"] = 0
            assign_tournament_conditions(tourney)
            save_tournament(tourney)
            by_grp = {g: [t["name"] for t in tourney["teams"] if t.get("group") == g] for g in ("A", "B")}
            groups_txt = "\n".join(f"**Group {g}** ({len(ns)}): {' · '.join(ns)}" for g, ns in by_grp.items())
            return await channel.send(
                f"🐐 **TBECS STARTED: {tourney['name']}!**\n{groups_txt}\n"
                f"Generated **{len(tourney['schedule'])} group-stage matches** "
                f"(28-team round robin per group) — play them in **any order**; "
                f"home fixtures at the home side's ground on its fixed pitch.\n"
                + (f"🎨 Defaults filled: {n_col} team colour(s), {n_logo} logo(s).\n" if (n_col or n_logo) else "")
                + f"🏁 Top {_TBC['stage1_qualifiers']} per group qualify — the GOAT XIs cannot, whatever their position.\n"
                f"⏭️ When the stage is done, the owner runs `cvt tbecs_next` for the Super 20 — nothing advances on its own."
            )

        if t_type == "t20_world_cup":
            teams_by_group = {"A": [], "B": [], "C": [], "D": []}
            for t in tourney["teams"]:
                teams_by_group[t["group"]].append(t["name"])
            all_matches = []
            for group, group_teams in teams_by_group.items():
                teams = list(group_teams)
                random.shuffle(teams)
                n = len(teams)
                for r in range(n - 1):
                    for i in range(n // 2):
                        t1, t2 = teams[i], teams[n - 1 - i]
                        all_matches.append({
                            "round": f"Group {group}", "stage": "group", "group": group,
                            "group_round": r + 1,
                            "team1": t1 if r % 2 == 0 else t2,
                            "team2": t2 if r % 2 == 0 else t1,
                            "status": "pending", "result": None,
                        })
                    teams.insert(1, teams.pop())
            random.shuffle(all_matches)
            schedule = [dict(m, match_id=i + 1) for i, m in enumerate(all_matches)]
            tourney["schedule"] = schedule
            tourney["status"] = "active"
            tourney["current_match_idx"] = 0
            assign_tournament_conditions(tourney)
            save_tournament(tourney)
            groups_txt = "\n".join(f"**Group {g}:** {' · '.join(teams_by_group[g])}" for g in "ABCD")
            return await channel.send(f"🏆 **TOURNAMENT STARTED: {tourney['name']}!** — T20 World Cup\n{groups_txt}\nGenerated **{len(schedule)} group stage matches** (interleaved){self._cond_note(tourney)}. Use `cv tournament status` to view fixtures!")

        # IPL - 10 teams, no groups: one flat 70-match league (14 per team) laid out as
        # 14 rounds of 5, then a Top-4 playoff off the single combined table.
        if t_type == "ipl":
            teams = [t["name"] for t in tourney["teams"]]   # add order = seeding
            tourney["schedule"] = generate_ipl_schedule(teams)
            tourney["status"] = "active"
            tourney["current_match_idx"] = 0
            assign_tournament_conditions(tourney)   # round-aware venues + conditions
            save_tournament(tourney)
            return await channel.send(
                f"🏆 **IPL STARTED: {tourney['name']}!**\n"
                f"Generated **{len(tourney['schedule'])} league matches** — **14 per team**, across "
                f"**14 rounds of 5** (every team plays once a round, 7 home & 7 away)"
                f"{self._cond_note(tourney)}.\n"
                f"Just like the real thing: each side meets **5 opponents twice** and the other "
                f"**4 once** — one combined points table, no groups.\n"
                f"🏅 Top 4 → **Qualifier 1** (1v2) & **Eliminator** (3v4) → **Qualifier 2** → **Final**.\n"
                f"`cv tournament status` for fixtures · `cv tournament standings` for the table."
            )

        # CCODI - 2 groups of 5, DOUBLE round robin organised into ROUNDS (each team
        # plays at most once per round; venues never repeat within a round) -> top 2
        # per group -> IPL-style knockout ladder (KO1/KO2 -> Q1/Eliminator -> Q2 -> Final).
        if t_type == "ccodi":
            teams_by_group = {"A": [], "B": []}
            for t in tourney["teams"]:
                teams_by_group.setdefault(t.get("group"), []).append(t["name"])
            # Circle method per group -> per-round pair lists (5 teams + BYE = 5 rounds
            # a leg, 2 matches + 1 bye per round). Leg 2 mirrors leg 1 home/away.
            rounds_by_group = {}
            for group in ("A", "B"):
                base = list(teams_by_group[group])
                random.shuffle(base)
                teams = base + (["BYE"] if len(base) % 2 else [])
                n = len(teams)
                leg1 = []
                for r in range(n - 1):
                    pairs = []
                    for i in range(n // 2):
                        a, b = teams[i], teams[n - 1 - i]
                        if a == "BYE" or b == "BYE":
                            continue
                        pairs.append((a, b) if r % 2 == 0 else (b, a))
                    leg1.append(pairs)
                    teams.insert(1, teams.pop())
                rounds_by_group[group] = leg1 + [[(b, a) for (a, b) in pairs] for pairs in leg1]
            # Global rounds: round r = group A's round r + group B's round r (4 matches).
            schedule, mid = [], 1
            for r in range(len(rounds_by_group["A"])):
                rnd_matches = ([("A", a, b) for a, b in rounds_by_group["A"][r]] +
                               [("B", a, b) for a, b in rounds_by_group["B"][r]])
                random.shuffle(rnd_matches)
                for group, a, b in rnd_matches:
                    schedule.append({
                        "match_id": mid, "round": r + 1, "stage": "group", "group": group,
                        "team1": a, "team2": b, "status": "pending", "result": None,
                    })
                    mid += 1
            tourney["schedule"] = schedule
            tourney["status"] = "active"
            tourney["current_match_idx"] = 0
            assign_tournament_conditions(tourney)   # round-aware venues + conditions
            save_tournament(tourney)
            n_rounds = len(rounds_by_group["A"])
            groups_txt = "\n".join(f"**Group {g}:** {' · '.join(teams_by_group[g])}" for g in ("A", "B"))
            return await channel.send(
                f"🏏 **CCODI STARTED: {tourney['name']}!**\n{groups_txt}\n"
                f"Generated **{len(schedule)} group matches** across **{n_rounds} rounds** — each group is a "
                f"**double round robin**; every team plays at most once per round and no venue repeats within a "
                f"round{self._cond_note(tourney)}.\n"
                f"🏆 Top 2 per group → **Knockout 1** (A1 v B1) & **Knockout 2** (A2 v B2) → winners to "
                f"**Qualifier 1**, losers to the **Eliminator** → **Qualifier 2** → **Final**.\n"
                f"`cv tournament status` for the round-wise fixtures · `cv tournament standings` for the tables."
            )

        # ACL - Akatsuki Cricket League (14-team single round robin -> Playoffs -> Super Cup)
        if t_type == "acl":
            teams = [t["name"] for t in tourney["teams"]]
            n = len(teams)  # 14, even - no BYE needed
            matchups = []
            for r in range(n - 1):  # 13 rounds
                round_matches = []
                for i in range(n // 2):  # 7 matches/round
                    t1, t2 = teams[i], teams[n - 1 - i]
                    round_matches.append((t1, t2) if r % 2 == 0 else (t2, t1))
                random.shuffle(round_matches)
                for m in round_matches:
                    matchups.append({"round": r + 1, "team1": m[0], "team2": m[1]})
                teams.insert(1, teams.pop())
            schedule = [{"match_id": i + 1, "round": m["round"], "stage": "league",
                         "team1": m["team1"], "team2": m["team2"], "status": "pending", "result": None}
                        for i, m in enumerate(matchups)]
            tourney["schedule"] = schedule
            tourney["status"] = "active"
            tourney["current_match_idx"] = 0
            assign_tournament_conditions(tourney)
            save_tournament(tourney)
            return await channel.send(
                f"🔴 **AKATSUKI CRICKET LEAGUE — {tourney['name']} HAS BEGUN!**\n"
                f"Generated **{len(schedule)} league matches** ({n} teams, single round robin){self._cond_note(tourney)}.\n"
                f"📋 Owners: use `cv tournament fixtures` to see your matches · `cv tournament standings` for the table.\n"
                f"🏆 After all 91 league games, a Manager runs `cv tournament generate_playoffs` to start the Top-6 Playoffs."
            )

        # Double Round Robin
        if t_type == "double_round_robin":
            teams = [t["name"] for t in tourney["teams"]]
            schedule = generate_round_robin_schedule(teams, double=True, stage="league")
            tourney["schedule"] = schedule
            tourney["status"] = "active"
            tourney["current_match_idx"] = 0
            assign_tournament_conditions(tourney)
            save_tournament(tourney)
            per_team = max(0, (len(teams) - 1) * 2)
            return await channel.send(
                f"🔁 **DOUBLE ROUND ROBIN STARTED: {tourney['name']}!**\n"
                f"Generated **{len(schedule)} matches** ({len(teams)} teams, {per_team} per team): "
                f"everyone plays everyone twice, once each way{self._cond_note(tourney)}.\n"
                f"Use `cv tournament status` to view fixtures · `cv tournament standings` for the table."
            )

        # Round Robin
        teams = [t["name"] for t in tourney["teams"]]
        schedule = generate_round_robin_schedule(teams)
        tourney["schedule"] = schedule
        tourney["status"] = "active"
        tourney["current_match_idx"] = 0
        assign_tournament_conditions(tourney)
        save_tournament(tourney)
        await channel.send(f"🏆 **TOURNAMENT STARTED: {tourney['name']}!**\nGenerated **{len(schedule)} matches** in the Round Robin stage{self._cond_note(tourney)}.\nUse `cv tournament status` to view it!")

    @staticmethod
    def _cond_note(tourney):
        m = tourney.get("conditions_mode", "manual")
        return {"auto": " · 🎲 auto conditions", "home": " · 🏟️ home-pitch conditions",
                "manual": " · 🎛️ manual conditions"}.get(m, "")

    # TBECS innings-break ads
    # Managed per server; shown at every innings end of a TBECS match (see
    # _maybe_send_tbecs_ads). Manager/admin/owner gated. Store is per-server, so these
    # work whether or not a TBECS tournament is currently live in the server.
    def _is_ad_manager(self, ctx):
        tourney = get_server_tournament(str(ctx.guild.id))
        return ((ctx.author.id in OWNER_IDS)
                or ctx.author.guild_permissions.administrator
                or (tourney and str(ctx.author.id) in tourney.get("managers", [])))

    async def _do_restore_schedule_prefix(self, ctx, tourney):
        teams = [t["name"] for t in tourney["teams"]]
        if len(teams) < 2: return await ctx.send("❌ Need at least 2 teams.")
        schedule = generate_round_robin_schedule(
            teams,
            double=(tourney.get("tournament_type") == "double_round_robin"),
            stage=("league" if tourney.get("tournament_type") == "double_round_robin" else None),
            shuffle=False,
        )
        tourney["schedule"] = schedule; tourney["status"] = "active"; tourney["current_match_idx"] = 0
        save_tournament(tourney)
        r1 = [m for m in schedule if m["round"] == 1]
        preview = "**Round 1:**\n" + "\n".join(f"  Match {m['match_id']}: {m['team1']} vs {m['team2']}" for m in r1)
        await ctx.send(embed=discord.Embed(title=f"✅ Schedule Restored — {tourney['name']}", description=preview, color=discord.Color.green()))

    def __init__(self, bot):  # generated; the first cog keeps the original __init__
        self.bot = bot
