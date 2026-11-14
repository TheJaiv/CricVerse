# A2 — Slash commands (grouped mirrors of the `cv` commands)

Spec: docs/superpowers/specs/2026-11-13-cricverse-lite-design.md §A2.

## Goal

Every everyday `cv` command also works as a grouped slash command, without renaming
or changing the prefix command. Owner tools get slash versions only in the owner's
home guild. Global top-level slash commands stay well under Discord's 100.

## Approach

Prefix commands stay exactly as they are. A new module, `cricverse/slash_bridge.py`,
builds an app command for each chosen prefix command from the command's own callback,
using discord.py's hybrid-command machinery (`HybridCommand` + `HybridAppCommand`).
discord.py already turns a prefix signature (`str`, `int`, `discord.Member`, a
keyword-only "rest of the line" string) into slash options and runs the callback with
a `Context` built from the interaction, so command bodies need no changes.

Converting the commands to `hybrid_command` in place was rejected: a hybrid group
renames the prefix command too (`/career daily` would make `cv daily` into
`cv career daily`), and the spec requires every `cv <name>` to keep working.

Behaviour of a bridged command:

1. Defer the interaction first, so a slow command never misses Discord's 3 seconds.
2. The first `ctx.send` answers the interaction. The bridge returns a channel copy of
   that message (`channel.fetch_message`), because interaction-token edits stop
   working after 15 minutes and some commands edit their reply for longer (live
   cards). If the fetch fails (ephemeral reply), the webhook message is returned.
3. Later `ctx.send` calls go to the channel as normal bot messages, so their edits
   and views work exactly as with the prefix command.
4. If the command finishes without sending anything (it posted through
   `ctx.channel.send`, or returned silently), the "thinking…" placeholder is deleted.

`CricVerseBot.get_context` returns the bridge `SlashContext` for interactions.
Nothing else calls `get_context` with an interaction today (TournamentCog uses
interactions directly).

## Command map

Global groups (new top-level names: 6; with today's 15 the total is 21):

- `/career` (24): start=start_career, profile, stats, balance, upgrade, fielding,
  fitness, rest, play, debut, scenario, schedule, season, history, ladder,
  leaderboard, quests, rename, retire, synctier, help=chelp, plus subgroups
  `coins` (daily, weekly, monthly), `club` (list=clubs, offers, sign, season=clubseason),
  `lobby` (create=create_match, join=joinmatch, leave=leavematch, show=lobby,
  start=startmatch, cancel=cancelmatch, swap, addbot).
- `/draft`: start=draft, wins=draft lb.
- `/team`: view=team, list=teams, save=saveteam, edit=editteam, delete=deleteteam.
- `/game`: over, verbose, resume, live=livematches, testplayer.
- `/stats`: conditions, counts, global=globalstats, compact=playerlistcompact.
- `/server` (administrator by default): log_channel=set_log_channel,
  update_channel=set_update_channel.

Home guild only (`CRICVERSE_HOME_GUILD_ID`; unset = not registered), `/owner`,
administrator by default: authadmin, cleanduplicates, dump_cache, expiring_tiers,
force_load, force_sync, list_subs, memstats, sratings, sync, sync_csv,
toggle_channel_lock, toggle_ratings_channel, deleteplayer, allratings,
conditionsreset, exportstats, playerlistratings, setcount, syncstats,
grant_premium, delete_career, bestpitch, bestxi (24).

Left out: commands that read `ctx.message` content, mentions or attachments
(giveaway_tier, importplayers, restore_tournament, importstats, squad), varargs
(remove_sub, srating, dummyrun), and commands that already have a slash command
(match, endmatch, help, searchplayer, playerlist, addplayer, updateplayer,
set_server_tier, set_user_tier, tournament). Owner checks stay inside the bodies.

## Tasks

1. **Bridge + spec test (TDD).** `tools/slash_bridge_test.py`, then
   `cricverse/slash_bridge.py`:
   - spec checks on the real bot: every mapped prefix command exists; names match
     Discord's rules; at most 25 entries per group; descriptions 1–100 chars; no
     varargs; global top-level count < 100; no mapped body reads `ctx.message`.
   - behaviour checks with a toy cog and a fake interaction driven through
     `_invoke_with_namespace`: defers first; str/int/keyword-only options reach the
     callback; first send answers the interaction and returns the channel copy;
     second send goes to the channel; silent command deletes the placeholder; a
     command error still reaches `on_command_error` and answers.
2. **Wire into the bot.** `cricverse/state.py`: `get_context` override,
   `setup_hook` adds the groups after the prefix cogs, `_command_signature` covers the
   home-guild commands, sync also syncs the home guild when its part changed.
   Add the bridge suite to `tools/run_tests.py`. Regenerate the command registry
   snapshot (intended change). Keep `tools/split_bot.py --merge` working: the bridge
   is a new hand-written module, so it is listed where the splitter keeps
   hand-written files, or the splitter is confirmed to leave it alone.
3. **Docs.** `cricverse/README.md` (how to add a slash mirror), `render.yaml` /
   hosting note for `CRICVERSE_HOME_GUILD_ID`, `/help` and `cv help` mention the
   slash groups where they list commands.
4. **Verify + review.** All suites on 3.11 and 3.14, commit, fresh final reviewer,
   fix, ledger in `.superpowers/sdd/2026-11-14-a2-slash/progress.md`.

## Risks

- The channel-copy fetch assumes the bot may edit its own interaction reply with its
  bot token (true for non-ephemeral replies). Cost if wrong: the first reply of a
  slash command cannot be edited after 15 minutes — same as a plain hybrid command.
- Commands with `wait_for("message")` still need the Message Content intent; slash
  does not remove that dependency (A2 does not convert them to modals).
