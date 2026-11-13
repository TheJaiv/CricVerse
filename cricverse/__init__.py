"""The CricVerse bot, split out of the one-file bot.py by tools/split_bot.py.

Importing the package (or any module in it) runs the old header of bot.py,
loads every module in LOAD_ORDER, then calls each module's _bind_later_names().
"""
from core.memory import tune_allocator
tune_allocator()   # cap glibc malloc arenas before any thread starts (Linux only)
import sys as _sys
from core import memory as _mem
from core.fonts import font_cache_entries
import discord
from discord import app_commands
from discord.ext import commands, tasks
import random
import re
import csv
import signal
import difflib
import asyncio
import threading
import io
import os
import time
import json
import hashlib
from PIL import Image, ImageDraw, ImageFont, ImageStat
from core.fonts import install_font_cache
install_font_cache()   # reuse TrueType fonts per thread instead of reloading per render
import math
from core.keep_alive import keep_alive
from engine.odi_simulation import execute_ball_math_odi, get_smart_ai_bowler_odi
from engine.t20_simulation import execute_ball_math_t20, get_smart_ai_bowler_t20
from engine.test_simulation import (
    TestMatch as TestMatchObj,
    simulate_session as _test_sim_session,
    simulate_innings as _test_sim_innings,
    simulate_match as _test_sim_match,
    simulate_one_over_verbose as _test_sim_one_over_verbose,
    simulate_n_overs_verbose as _test_sim_n_overs_verbose,
    simulate_one_ball_interactive as _test_sim_one_ball,
    prepare_over_interactive as _test_prepare_over,
    PITCH_TYPES as TEST_PITCH_TYPES,
    WEATHER_TYPES as TEST_WEATHER_TYPES,
    TEAM_ALPHA, TEAM_BETA,
    _check_result as _test_check_result,
    _start_next_innings as _test_start_next_innings,
    _format_scorecard as _test_format_scorecard,
    _player_of_match as _test_player_of_match,
)
from engine.test_image import (
    generate_test_summary_image as _ti_summary,
    generate_test_scorecard_image as _ti_scorecard,
)
from league.tournament_manager import get_server_tournament, save_tournament, get_tournament_standings, _build_status_pages, _build_flat_pages, _build_ccodi_round_pages, _build_status_embed, TournamentStatusView, generate_t20wc_points_table, generate_t20wc_super8_table, T20StandingsView, generate_t20wc_knockouts_image, generate_t20wc_match_banner, acl_generate_playoffs, acl_bracket_embed, _acl_get, _acl_try_advance, revert_tournament_match, rebuild_tournament_stats, repair_tournament_schedule, _tm_next_mid, owner_can_launch, build_team_fixtures_embed, generate_acl_points_table, assign_tournament_conditions, canonical_pitch, canonical_weather, ALL_PITCHES, ALL_WEATHER, TournamentLeaderboardView, build_player_stats_embed, find_player_in_tournament, PlayerStatsTeamSelectView, stadiums_enabled, default_stadium_pool, get_stadium_pool, canonical_stadium, reroll_stadiums, DEFAULT_ACL_STADIUMS, SquadConfirmView, build_squad_confirm_text, build_squad_confirm_embed, match_order_gate, MATCH_ORDER_LABELS, build_tournament_summary_embeds, generate_round_robin_schedule, generate_ipl_schedule, ipl_try_advance, build_standings_message, compress_logo_bytes, sanitize_stored_logos, rename_team, EVENT_THEMES, event_theme, event_theme_key, theme_logo_file, generate_theme_points_table, is_test_match as _tm_is_test
from league.custom_tournament import (
    CustomSetupView, custom_try_advance, custom_start_error, custom_generate_first_stage,
    build_custom_standings_message, custom_config_summary_lines, custom_repair_schedule,
    adopt_league_as_custom,
    stage_letters as custom_stage_letters,
)
from league.tournament_manager import _LOGO_BYTES  # tournament logo cache, shown in cv memstats
from league import rating_league
from league.rating_league import (
    RATING_CONFIG, is_rating_tournament, create_rating_tournament, create_open_match,
    rating_standings, rating_board_embed, rating_bracket_embed,
    generate_rating_playoffs, apply_tournament_boosts, apply_boost,
    BOOST_COST, BOOST_MAX_PER_PLAYER, BOOST_MAX_PER_TEAM,
)
from core.subscription_manager import (
    load_data_from_bin, load_tournament_data_from_bin,
    save_data_to_bin, save_tournament_data_to_bin,
    get_command_digest, set_command_digest,
    check_potential_quota, consume_quota,
    update_user_tier, update_server_tier, get_auth_admins, toggle_auth_admin,
    bulk_grant_tier, list_expiring_subs, list_all_subs, remove_subs_by_indexes,
    get_all_players, add_player, add_players_bulk, update_player, delete_players, clean_duplicate_players,
    get_tier_status, is_channel_restricted, toggle_restricted_channel,
    is_ratings_channel, toggle_ratings_channel,
    get_match_log_channel, set_match_log_channel, clear_match_log_channel, DB_CACHE,
    get_player_update_channel, get_all_player_update_channels,
    set_player_update_channel, clear_player_update_channel,
    get_match_counts, increment_match_count, set_match_count,
    apply_server_overrides, set_server_override, reset_server_override, get_server_overrides,
    record_draft_pvp, record_draft_ai, get_draft_stats,
    save_custom_team, get_custom_team, delete_custom_team, list_custom_teams,
)
from league import draft_mode as dm
from core import global_stats as gstats
from core import conditions_stats as cstats

# ---- Setup & configuration ----
from core.owners import ADMIN_DISCORD_ID, OWNER_IDS

import importlib as _importlib

LOAD_ORDER = (
    "cricverse.access",
    "cricverse.views.lobby",
    "cricverse.state",
    "cricverse.guards",
    "cricverse.lifecycle",
    "cricverse.models.match",
    "cricverse.sim",
    "cricverse.dummy",
    "cricverse.render.embeds",
    "cricverse.render.scorecard",
    "cricverse.render.emoji",
    "cricverse.render.themes",
    "cricverse.render.full_scorecard",
    "cricverse.render.ccodi",
    "cricverse.render.tbecs",
    "cricverse.match.flow",
    "cricverse.views.over_hub",
    "cricverse.career_matches",
    "cricverse.views.setup",
    "cricverse.listener",
    "cricverse.slash_match",
    "cricverse.test_match",
    "cricverse.help",
    "cricverse.impact",
    "cricverse.players",
    "cricverse.admin_db",
    "cricverse.owner",
    "cricverse.csv_import",
    "cricverse.stats_boards",
    "cricverse.conditions",
    "cricverse.views.global_board",
    "cricverse.cogs.base",
    "cricverse.cogs.admin",
    "cricverse.cogs.match",
    "cricverse.cogs.stats",
    "cricverse.cogs.draft",
    "cricverse.cogs.career",
    "cricverse.cogs.tournament",
    "cricverse.cogs.registry",
)

for _name in LOAD_ORDER:
    _importlib.import_module(_name)
for _name in LOAD_ORDER:
    _bind = getattr(_importlib.import_module(_name), "_bind_later_names", None)
    if _bind is not None:
        _bind()
