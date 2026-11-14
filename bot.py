"""Starts the bot: `python bot.py`. The code lives in the cricverse package."""
import sys as _sys
import discord
import os
from core.keep_alive import keep_alive
if __name__ == "__main__":
    # `python bot.py` runs this file as __main__. Code in league/ and core/ does
    # lazy `from bot import X`; without this alias that would load a second copy
    # of the whole bot (a second CricketBot, empty match registries).
    _sys.modules.setdefault("bot", _sys.modules[__name__])

import cricverse  # noqa: F401  (loads every module of the bot)
from cricverse.state import bot

# Every top-level name of the one-file bot.py and the module that now holds
# it, so `import bot; bot.X` keeps working for tests and tools.
_HOMES = {
    "cricverse": (
        "ADMIN_DISCORD_ID", "ALL_PITCHES", "ALL_WEATHER", "BOOST_COST", "BOOST_MAX_PER_PLAYER", "BOOST_MAX_PER_TEAM",
        "CustomSetupView", "DB_CACHE", "DEFAULT_ACL_STADIUMS", "EVENT_THEMES", "Image", "ImageDraw",
        "ImageFont", "ImageStat", "MATCH_ORDER_LABELS", "OWNER_IDS", "PlayerStatsTeamSelectView", "RATING_CONFIG",
        "SquadConfirmView", "T20StandingsView", "TEAM_ALPHA", "TEAM_BETA", "TEST_PITCH_TYPES", "TEST_WEATHER_TYPES",
        "TestMatchObj", "TournamentLeaderboardView", "TournamentStatusView", "_LOGO_BYTES", "_acl_get", "_acl_try_advance",
        "_build_ccodi_round_pages", "_build_flat_pages", "_build_status_embed", "_build_status_pages", "_mem", "_sys",
        "_test_check_result", "_test_format_scorecard", "_test_player_of_match", "_test_prepare_over", "_test_sim_innings", "_test_sim_match",
        "_test_sim_n_overs_verbose", "_test_sim_one_ball", "_test_sim_one_over_verbose", "_test_sim_session", "_test_start_next_innings", "_ti_scorecard",
        "_ti_summary", "_tm_is_test", "_tm_next_mid", "acl_bracket_embed", "acl_generate_playoffs", "add_player",
        "add_players_bulk", "adopt_league_as_custom", "app_commands", "apply_boost", "apply_server_overrides", "apply_tournament_boosts",
        "assign_tournament_conditions", "asyncio", "build_custom_standings_message", "build_player_stats_embed", "build_squad_confirm_embed", "build_squad_confirm_text",
        "build_standings_message", "build_team_fixtures_embed", "build_tournament_summary_embeds", "bulk_grant_tier", "canonical_pitch", "canonical_stadium",
        "canonical_weather", "check_potential_quota", "clean_duplicate_players", "clear_match_log_channel", "clear_player_update_channel", "commands",
        "compress_logo_bytes", "consume_quota", "create_open_match", "create_rating_tournament", "cstats", "csv",
        "custom_config_summary_lines", "custom_generate_first_stage", "custom_repair_schedule", "custom_stage_letters", "custom_start_error", "custom_try_advance",
        "default_stadium_pool", "delete_custom_team", "delete_players", "difflib", "discord", "dm",
        "event_theme", "event_theme_key", "execute_ball_math_odi", "execute_ball_math_t20", "find_player_in_tournament", "font_cache_entries",
        "generate_acl_points_table", "generate_ipl_schedule", "generate_rating_playoffs", "generate_round_robin_schedule", "generate_t20wc_knockouts_image", "generate_t20wc_match_banner",
        "generate_t20wc_points_table", "generate_t20wc_super8_table", "generate_theme_points_table", "get_all_player_update_channels", "get_all_players", "get_auth_admins",
        "get_command_digest", "get_custom_team", "get_draft_stats", "get_match_counts", "get_match_log_channel", "get_player_update_channel",
        "get_server_overrides", "get_server_tournament", "get_smart_ai_bowler_odi", "get_smart_ai_bowler_t20", "get_stadium_pool", "get_tier_status",
        "get_tournament_standings", "gstats", "hashlib", "increment_match_count", "install_font_cache", "io",
        "ipl_try_advance", "is_channel_restricted", "is_rating_tournament", "is_ratings_channel", "json", "keep_alive",
        "list_all_subs", "list_custom_teams", "list_expiring_subs", "load_data_from_bin", "load_tournament_data_from_bin", "match_order_gate",
        "math", "os", "owner_can_launch", "random", "rating_board_embed", "rating_bracket_embed",
        "rating_league", "rating_standings", "re", "rebuild_tournament_stats", "record_draft_ai", "record_draft_pvp",
        "remove_subs_by_indexes", "rename_team", "repair_tournament_schedule", "reroll_stadiums", "reset_server_override", "revert_tournament_match",
        "sanitize_stored_logos", "save_custom_team", "save_data_to_bin", "save_tournament", "save_tournament_data_to_bin", "set_command_digest",
        "set_match_count", "set_match_log_channel", "set_player_update_channel", "set_server_override", "signal", "stadiums_enabled",
        "tasks", "theme_logo_file", "threading", "time", "toggle_auth_admin", "toggle_ratings_channel",
        "toggle_restricted_channel", "tune_allocator", "update_player", "update_server_tier", "update_user_tier",
    ),
    "cricverse.access": (
        "CAREER_GUI_ENABLED", "CAREER_MODE_ENABLED", "CAREER_PUBLIC", "CM", "LOG_CHANNEL_ID", "_CAREER_OK",
        "_CAREER_SOON", "_TIER_ROLE_COLORS", "_TIER_ROLE_PREFIX", "_attr_bar", "_can_use_career", "_career_attrs",
        "_career_err", "_gui_err", "_is_career_staff", "_is_premium", "_log_env", "_sync_tier_role",
        "_tier_embed_color", "career_clubs", "career_condition", "career_drs", "career_fielding", "career_live",
        "career_match", "career_season", "career_ui", "load_careers",
    ),
    "cricverse.views.lobby": (
        "LeaderboardView", "_LB_CATS", "_build_lb_embed", "_get_live_lobby", "_lobby_embed",
    ),
    "cricverse.state": (
        "CricketBot", "_format_match_no_label", "_increment_match_count", "_set_match_count", "active_drafts", "active_games",
        "active_setups", "active_test_matches", "bot", "draft_players", "draft_tasks", "setup_states",
    ),
    "cricverse.guards": (
        "CONTROL_DENIED", "MATCH_IDLE_TIMEOUT", "MATCH_MAX_LIFETIME", "_active_channel_ids", "_channel_busy_msg", "_channel_has_activity",
        "_channel_link", "_channel_manager_ids", "_channel_player_ids", "_channel_setup_state", "_describe_match", "_describe_test",
        "_may_control_channel", "_touch_channel", "channel_activity", "channel_started",
    ),
    "cricverse.lifecycle": (
        "_stats_shutdown_backup", "_track_interaction_activity", "auto_sync_db", "global_stats_backup", "memory_trim", "on_ready",
        "reap_idle_matches",
    ),
    "cricverse.models.match": (
        "BatterStats", "BowlerStats", "ClubMatch", "CricketMatch", "InningsState", "TEAMS_DATA",
        "_EQUAL_TEMPLATE", "_PROTAGONIST_NAMES", "_RIVAL_NAMES", "_TEST_DIFFICULTY", "_TEST_WK_SLOT", "_TestDifficultyView",
        "_TestFormatView", "_apply_order_pins", "_bowler_is_bot", "_build_equal_xi", "_clamp_rt", "_db_rated",
        "_is_bot_uid", "_is_career_match", "_match_max_wickets", "_scaled_xi_from_template", "_striker_is_bot", "build_test_away_xi",
        "build_test_home_xi",
    ),
    "cricverse.sim": (
        "_ODI_ENGINE_MIN_OVERS", "_bowling_options", "_build_tournament_sim_match", "_can_bowl", "_dismissed_batter", "_impact_add_bowler",
        "_impact_insert_batter", "_impact_replace_batter", "_impact_spare_batter", "_is_pure_bowler", "_live_team", "_plan_impact_batting_boost",
        "_plan_impact_complete_attack", "_run_full_match_sync", "_run_full_test_sync", "_sim_super_over", "_test_innings_summary", "apply_impact_plan",
        "build_second_innings", "execute_ball_math", "get_smart_ai_bowler", "plan_ai_impact_swaps", "prepare_second_innings_rosters", "swap_impact_player",
    ),
    "cricverse.dummy": (
        "_DUMMY_RUN", "_DUMMY_TEAM_NAMES", "_dummy_embed", "_simulate_dummy_match", "_simulate_dummy_test_match",
    ),
    "cricverse.render.embeds": (
        "get_player_of_the_match", "render_embed_scoreboard", "render_full_scorecard_embed", "render_wicket_summary",
    ),
    "cricverse.render.scorecard": (
        "_match_round_label", "build_stored_scorecard_embeds", "extract_scoreboard_data", "extract_scorecard_players", "generate_final_score_image", "reconstruct_scorecard_data",
    ),
    "cricverse.render.emoji": (
        "_EMOJI_IMG_CACHE", "_download_emoji_img", "_fetch_emoji_img",
    ),
    "cricverse.render.themes": (
        "_acl_font", "_tpl_font", "generate_acl_match_summary", "generate_ica_match_summary", "generate_t20wc_scorecard",
    ),
    "cricverse.render.full_scorecard": (
        "generate_scorecard_from_data",
    ),
    "cricverse.render.ccodi": (
        "_CCODI_BAT_COLS", "_CCODI_BAT_ROW_H", "_CCODI_BOWL_COLS", "_CCODI_BOWL_ROW_H", "_CCODI_EXTRAS_VX", "_CCODI_FLAG_SZ",
        "_CCODI_LEFT_CX", "_CCODI_PANELS", "_CCODI_RECOLOR", "_CCODI_ROW_H", "_CCODI_RR_VX", "_CCODI_SCORE_CX",
        "_ccodi_font", "_ccodi_recolor_panel", "generate_ccodi_scorecard", "generate_ccodi_scorecard_from_data", "generate_tournament_score_image",
    ),
    "cricverse.render.tbecs": (
        "_TBECS_HUE_HI", "_TBECS_HUE_LO", "_TBECS_SC", "_TBECS_SC_BAR", "_TBECS_SC_BAT_COLS", "_TBECS_SC_BOWL_COLS",
        "_TBECS_SC_EXTRAS_VX", "_TBECS_SC_LEFT_CX", "_TBECS_SC_LOGO", "_TBECS_SC_OVERS_RX", "_TBECS_SC_RR_VX", "_TBECS_SC_TINT",
        "_tbecs_chamf", "_tbecs_tint_panel", "generate_tbecs_scorecard", "generate_tbecs_scorecard_from_data",
    ),
    "cricverse.match.flow": (
        "ODISuperOverPrompt", "SuperOverOpenersView", "_auto_loop_guard", "_innings_finished", "_loop_current_innings_bbb", "_loop_current_innings_simulation",
        "_loop_entire_match_simulation", "_maybe_send_tbecs_ads", "_so_auto_openers", "_so_reorder_batting", "_step_over_handoff", "_step_over_stop_here",
        "advance_match_loop", "begin_super_over_innings", "handle_innings_end", "loop_current_innings_bbb", "loop_current_innings_simulation", "loop_entire_match_simulation",
        "trigger_super_over",
    ),
    "cricverse.views.over_hub": (
        "ActionButton", "BattingView", "DRSView", "FieldingView", "OverControlHubView", "PaceBowlingView",
        "SpinBowlingView", "_FieldButton", "_THEME_LOGO_CACHE", "_award_dropped_runs", "_career_result_line", "_career_summary_image",
        "_career_turn", "_end_career_broadcast", "_innings_is_over", "_insert_next_batter", "_maybe_fielding_chance", "_overcard_batter_id",
        "_overcard_controller_id", "_resolve_fielding", "_run_career_review", "_send_career_commentary", "_send_scoreboard", "_send_wicket_summary",
        "_theme_logo_bytes", "prompt_batter_shot", "prompt_bowler_then_hub", "prompt_new_over_bowler", "prompt_next_batter", "prompt_over_pacing_hub",
        "run_interactive_delivery_sequence",
    ),
    "cricverse.career_matches": (
        "ClubNameModal", "ClubNameView", "ScenarioConfirmView", "_DEBUT_OVERS", "_DEBUT_TARGET", "_SCENARIO_DEFS",
        "_SEASON_FIRST", "_SEASON_LAST", "_ScenarioDiffSelect", "_academy_player", "_apply_club_names", "_build_club_team",
        "_build_debut_teams", "_challenge_attack", "_challenge_batting", "_club_begin_toss", "_club_match_payout", "_scenario_player_team",
        "_season_ai_player", "_season_squad", "handle_debut_end", "handle_scenario_end", "prompt_club_openers", "start_club_match",
        "start_debut_match", "start_scenario_match", "start_season_match", "start_story_match",
    ),
    "cricverse.views.setup": (
        "CaptainSelectView", "CustomOversModal", "FormatSelectView", "ImpactPlayerView", "MatchSetupState", "PitchWeatherView",
        "PreTossCallView", "PreTossDecisionView", "Team1VerifyView", "Team2VerifyView", "TossCallView", "TossDecisionView",
        "TournamentSubSelectView", "_CAPTAIN_MARK_RE", "_NOBOWL_MARK_RE", "_captain_skill_field", "_finalize_captain", "_has_wk",
        "_player_strength", "_role_short", "_saved_team_lineup", "_saved_teams_hint", "_setup_cancelled_check", "_strip_captain_mark",
        "_strip_nobowl_mark", "after_team1_xi", "apply_captain_boost", "apply_toss_decision", "ask_pitch_and_weather", "ask_team1_name",
        "ask_team1_xi", "ask_team2_name", "ask_team2_xi", "begin_pre_toss", "captain_note", "continue_to_xi",
        "format_xi_display", "handle_captain_step", "parse_pasted_roster", "proceed_to_conditions", "prompt_tournament_xi", "start_match",
        "with_captain",
    ),
    "cricverse.listener": (
        "on_message",
    ),
    "cricverse.slash_match": (
        "TestImageToggleView", "TestMultipleOversModal", "TestScorecardView", "_TEST_SESSION_NAMES", "_TEST_SESSION_NAMES_PINK", "_render_test_innings_embed",
        "_render_test_session_embed", "_split_text_chunks", "_test_finish_match", "_test_post_innings_logic", "_test_potm_name", "_test_session_commentary",
        "_test_session_name", "_test_take_snapshot", "generate_test_scorecard_image", "generate_test_summary_image", "match_cmd", "render_test_embed",
        "render_test_final_embed",
    ),
    "cricverse.test_match": (
        "TestDeclareConfirmView", "TestInteractiveBowlerSelectView", "TestInteractiveDeliveryView", "TestInteractiveShotView", "TestSimView", "_begin_test_match",
        "_force_end_channel", "_test_ai_batting", "_test_ai_bowling", "_test_batting_owner", "_test_bowling_owner", "_test_ia_ball_result",
        "_test_ia_show_delivery", "_test_ia_show_shot", "_test_ia_start_over", "endmatch_cmd", "on_start_tournament_match", "simulatematch_cmd",
    ),
    "cricverse.help": (
        "HelpNavigator", "ImpactPlayerSelectView", "_help_admin_embed", "_help_home_embed", "_help_match_embed", "_help_owner_embed",
        "_help_players_embed", "_help_tournament_embed", "help_cmd", "impact_player_cmd",
    ),
    "cricverse.impact": (
        "AI_IMPACT_DECIDE_SECS", "AI_IMPACT_EDIT_SECS", "AutoImpactPromptView", "_AutoImpactEditView", "_impact_manager_uid", "_impact_plan_embed",
        "_offer_impact_plan", "run_over_break_impact",
    ),
    "cricverse.players": (
        "AddPlayerModal", "PlayerRoleView", "UpdatePlayerModal", "_ARCH_OPTIONS", "_ROLE_DISPLAY", "_ROLE_OPTIONS",
        "_batting_order", "_best_xi", "_build_playerlist_csv_txt", "_build_playerlist_ratings_txt", "_build_playerlist_txt", "_can_see_ratings",
        "_is_server_pro", "_player_overall", "addplayer_slash", "my_tier_cmd", "playerlist_cmd", "resolve_default_subs",
        "resolve_default_xi", "searchplayer", "send_player_profile", "srating_slash", "updateplayer_slash",
    ),
    "cricverse.admin_db": (
        "_ARCH_AGGRESSION", "_PLAYER_FIELDS", "_rating_move", "_style_shift", "broadcast_player_update", "build_player_added_embed",
        "build_player_update_embed", "log_db_update", "player_update_details",
    ),
    "cricverse.owner": (
        "CSVSyncConfirmView", "CustomHelpCommand", "DraftModeView", "_AI_TEAM_NAMES", "_record_draft_result", "set_server_tier_cmd",
        "set_user_tier_cmd", "to_bool",
    ),
    "cricverse.csv_import": (
        "_CSV_HEADER_ALIASES", "_CSV_ROLE_ALIASES", "_normalize_csv_role", "_parse_players_csv",
    ),
    "cricverse.stats_boards": (
        "GS_BOARDS", "GlobalPlayerCardView", "_GS_FMT_EMOJI", "_GS_FMT_LABELS", "_gs_board_rows", "build_gs_board_embed",
        "build_gs_player_embed",
    ),
    "cricverse.conditions": (
        "ConditionsView", "_COND_WEATHER_EMOJI", "_cond_bowling_line", "_conditions_combo_embed", "_conditions_embed", "_conditions_overview_embed",
        "_conditions_pitch_embed",
    ),
    "cricverse.views.global_board": (
        "GlobalBoardView",
    ),
    "cricverse.cogs.registry": (
        "add_prefix_cogs",
    ),
}
_NAMES = {name: module for module, names in _HOMES.items() for name in names}


def __getattr__(name):
    module = _NAMES.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    import importlib
    return getattr(importlib.import_module(module), name)

# ---- Startup sequence ----

if __name__ == "__main__":
    import time as _time
    from core import errors as _errors

    # One log format for the bot and discord.py (Render's log view is searchable),
    # and Sentry when SENTRY_DSN is set. See docs/RENDER.md.
    _errors.setup_logging()
    _errors.init_error_reporting()

    # The keep-alive web server exists ONLY to satisfy PaaS free tiers that kill a
    # service with no open HTTP port / no inbound traffic (Render, Railway, ...). Those
    # platforms set PORT; a VPS does not. So: start it when PORT is set, skip it
    # otherwise. A bot is a long-lived outbound connection, not a web service - on a
    # VPS under systemd there is nothing to keep awake.
    if os.environ.get("PORT"):
        keep_alive()
    else:
        print("No PORT set - running as a plain worker process (no keep-alive server).")

    TOKEN = os.environ.get("DISCORD_TOKEN")
    if not TOKEN:
        print("CRITICAL ERROR: DISCORD_TOKEN environment variable is missing!")
    else:
        try:
            bot.run(TOKEN, log_handler=None)  # logging already set up above
        except discord.HTTPException as e:
            # 429 at login == Cloudflare error 1015: the HOST'S IP is rate-limited, which
            # on shared PaaS addresses is usually a neighbour's doing, not ours. Exiting
            # immediately means the supervisor restarts and logs straight back in, which
            # keeps the ban alive - so back off first. systemd's RestartSec adds a second
            # layer of the same protection (see DEPLOY.md).
            if getattr(e, "status", None) == 429:
                print("429 / Cloudflare 1015 at login: host IP is temporarily rate-limited by Discord.")
                print("   Backing off ~12 min before exit to avoid a restart storm that sustains the ban.")
                print("   If this repeats, STOP the service and leave it down for ~1 hour.")
                _time.sleep(720)
            raise
