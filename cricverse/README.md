# The `cricverse` package

This package is the bot. It used to be one 19,000-line `bot.py`; that file was split
into the modules below by `tools/split_bot.py`, without changing any code inside the
functions and classes. `bot.py` is now a short entry point, and Render still starts
the bot with `python bot.py`.

Every prefix command, slash command and event registers exactly as before. That is
checked in CI by `tools/command_registry_test.py` against the snapshot in
`tools/command_registry.json`.

## How the modules load

`cricverse/__init__.py` holds the old file's header (all the imports from `core/`,
`league/`, `career/` and `engine/`, plus `tune_allocator()` and
`install_font_cache()`), then imports every module in `LOAD_ORDER`, which is the
order the code had in the one-file `bot.py`.

A module can use names from two kinds of other modules:

- **Earlier in `LOAD_ORDER`:** imported at the top of the module, as usual.
- **Later in `LOAD_ORDER`:** the module cannot import them at the top, because they
  do not exist yet while it loads. Instead each such module ends with a
  `_bind_later_names()` function, and `cricverse/__init__.py` calls all of them once
  every module has loaded. These names are only used inside functions, so they are
  always bound before any of that code runs.

If you add a name by hand, follow the same rule: import it at the top when its module
is earlier in `LOAD_ORDER`, otherwise add it to `_bind_later_names()` (or import it
inside the function that uses it). Using a later module's name while a module is
still loading (in a decorator, a default argument, a class body or a top-level
statement) does not work; move the code or the name instead.

`import bot; bot.X` still works for every top-level name the one-file `bot.py` had:
`bot.py` keeps a table of where each name went and looks it up on first use. New code
should import from the module that holds the name.

## Modules

| Module | What is in it |
|---|---|
| `access.py` | Career flags, log channel, permission helpers and tier roles. |
| `views/lobby.py` | Club lobby embed and the career leaderboard view. |
| `state.py` | Match counters, the `CricketBot` class, the `bot` instance and live match registries (`active_games`, `active_setups`). |
| `guards.py` | Idle-match reaper limits, channel activity, and who may control a match. |
| `lifecycle.py` | Background loops, `on_ready` and interaction tracking. |
| `models/match.py` | Test-player XIs, batter/bowler/innings state, `CricketMatch` and `ClubMatch`. |
| `sim.py` | Simulation routing and the automatic impact player. |
| `dummy.py` | Owner data-farm runs. |
| `render/embeds.py` | Embed scoreboards. |
| `render/scorecard.py` | Final score image, scorecard extraction and storage. |
| `render/emoji.py` | Emoji image download and cache. |
| `render/themes.py` | T20 World Cup, ACL and ICA summary cards. |
| `render/full_scorecard.py` | The main scorecard image. |
| `render/ccodi.py` | CCODI scorecard. |
| `render/tbecs.py` | TBECS scorecard. |
| `match/flow.py` | Match progression, the match loops and super overs. |
| `views/over_hub.py` | Over hub and the bowling, batting and DRS views. |
| `career_matches.py` | Debut, scenario and club career matches. |
| `views/setup.py` | Step-by-step match setup. |
| `listener.py` | Chat input listener (`on_message`). |
| `slash_match.py` | `/match` and Test match rendering. |
| `test_match.py` | Interactive Test matches, `/simulatematch` and tournament match start. |
| `help.py` | Help embeds, the help navigator and `/impact_player`. |
| `impact.py` | Over-break impact player offer. |
| `players.py` | Player search, lists, and the add/update player modals. |
| `admin_db.py` | Player update embeds and logging. |
| `owner.py` | Owner slash commands, the help command class, draft view and CSV sync view. |
| `slash_bridge.py` | Grouped slash versions of the prefix commands (`/career`, `/team`, `/owner`, ...). |
| `csv_import.py` | CSV player import parsing. |
| `stats_boards.py` | Global stats boards. |
| `conditions.py` | Pitch and weather embeds. |
| `views/global_board.py` | Global stats board view. |

## Prefix command cogs

The old `PrefixCog` is now a shared base class plus six cogs. A command lives in the
cog of its top-level command; subcommands stay with their group.

| Cog | Module | Commands |
|---|---|---|
| `PrefixCogBase` | `cogs/base.py` | No commands. The helper methods every cog uses, and `cog_after_invoke` (the tournament audit log), which runs for every prefix command as before. |
| `AdminCog` | `cogs/admin.py` | Owner and server settings: sync, memory, player database, tiers, channels. Also binds the help command and holds `on_command_error`. Added first. |
| `MatchCog` | `cogs/match.py` | Playing matches. |
| `StatsCog` | `cogs/stats.py` | Global stats, conditions, match counts, player search and lists. |
| `DraftCog` | `cogs/draft.py` | Draft, saved teams, best XI and pitch, dummy runs. |
| `CareerCog` | `cogs/career.py` | Career mode and the club match lobby. |
| `TournamentPrefixCog` | `cogs/tournament.py` | The `cv tournament` group (all its subcommands) and the squad shortcut. |

`cogs/registry.py` has `add_prefix_cogs(bot)`, which `CricketBot.setup_hook` calls.
Commands and listeners must not go in `PrefixCogBase`: discord.py collects commands
and listeners from base classes too, so each would register six times.

## Bringing over edits made to the old one-file `bot.py`

If someone changed the one-file `bot.py` somewhere else (for example on a branch that
started before the split), `--merge` carries those changes into the package instead
of copying them by hand. It keeps everything else: changes this branch made to
`bot.py` before the split, and edits made to the package by hand since.

1. Save their one-file `bot.py` somewhere outside the package, for example
   `/tmp/their_bot.py`, or note the commit it is in. Also find the commit their copy
   started from (their base). For the owner's copy that was snapshotted on
   2026-11-13 the base is `93d20e8`.
2. Run:
   ```
   python3 tools/split_bot.py --merge /tmp/their_bot.py --base 93d20e8
   ```
   (`--merge` and `--base` each take a file path or a commit.) It prints every file
   it changed. Look at `git diff`: it shows exactly what their edits changed.
3. Lines both sides changed come out as conflict markers (`<<<<<<<`), with three
   parts: the package now, the package as generated, and with their edits. Keep what
   both sides meant (often: this branch's line plus their change next to it), delete
   the markers. A conflict in the one-file merge itself stops before touching the
   package and writes `bot.merged.py`; fix that file, then run
   `python3 tools/split_bot.py --merge bot.merged.py --base <SOURCE_COMMIT>`.
4. If the splitter stops with an error, the messages say what to do. The usual ones:
   - a new top-level name is used while a module loads but defined in a later module:
     move that module's anchor in the `MODULES` table, or move the new code;
   - a new prefix command is in no cog: add its method name to a row of `COGS`;
   - a name is defined twice in different modules: rename one of them.
5. Run `python3 tools/run_tests.py`. If their edits changed a command on purpose,
   update the registry snapshot (next section).

New top-level code lands in the module that holds the statement above it.

How it works: first it merges their edits (their base to their file) into the
one-file `bot.py` at `SOURCE_COMMIT`, the one the package was generated from. Then,
for each generated file, it merges the change their edits make to the split output
into the file as it is on disk.

`--source` and `--from-commit` still exist, but they regenerate every file from one
`bot.py` and so overwrite every edit made to the package since; use them only to
rebuild from scratch. `python3 tools/split_bot.py --check` tells you whether the
package still matches the commit in `SOURCE_COMMIT` exactly (after the A3 render
changes it no longer does, which is expected). Nothing in CI runs `--check`.

## Slash versions of prefix commands

`slash_bridge.py` gives the everyday prefix commands grouped slash versions:
`/career`, `/draft`, `/team`, `/game`, `/stats`, `/server` everywhere, and `/owner` in
the home server only (`CRICVERSE_HOME_GUILD_ID`). Each one runs the prefix command's
own callback, so there is one body per command and `cv <name>` is unchanged.

To give another prefix command a slash version, add `"slash name": "prefix name"` to
`GLOBAL_GROUPS` (or `HOME_GROUPS`) and run `tools/slash_bridge_test.py`. The test
rejects commands Discord cannot represent or the bridge cannot run:

- `*args` parameters (slash options are fixed; use a keyword-only "rest of line"
  string instead);
- bodies that read the invoking message (`ctx.message.attachments`, mentions,
  replies): a slash invocation has no message;
- more than 25 entries in a group, names over 32 characters, descriptions over 100.

The slash description is the first line of the command's `help=` text.

A command body sees a normal `Context`. Its first `ctx.send` answers the interaction
(and returns a channel message, so edits keep working after Discord's 15-minute
interaction limit); later sends are ordinary channel messages. A command that is
silent for 1.5 seconds is shown as "thinking..." so Discord does not time it out.

## When you change commands on purpose

`tools/command_registry_test.py` fails when a command, alias, help text, argument,
check, slash option or event changes, and prints a diff. If the change is intended:

```
python3 tools/command_registry_test.py --update
```

Then commit the new `tools/command_registry.json` with the change, so the diff shows
up in review.
