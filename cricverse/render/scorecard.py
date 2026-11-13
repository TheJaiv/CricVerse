"""Final score image, scorecard extraction and storage."""
import discord
import io
import os
from PIL import Image, ImageDraw, ImageFont
from core.subscription_manager import DB_CACHE
from cricverse.state import _format_match_no_label
from cricverse.models.match import CricketMatch, _match_max_wickets
from cricverse.render.embeds import get_player_of_the_match


def generate_final_score_image(match: CricketMatch) -> io.BytesIO:
    # 1200x850 Symmetrical Grid Canvas
    img = Image.new("RGB", (1200, 850), color="#FFFFFF") 
    d = ImageDraw.Draw(img)

    try:
        font_large = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 48)
        font_title = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 32)
        font_bold = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 24)
        font_small = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", 20)
        font_micro = ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 13)
    except:
        font_large = ImageFont.load_default()
        font_title = ImageFont.load_default()
        font_bold = ImageFont.load_default()
        font_small = ImageFont.load_default()
        font_micro = ImageFont.load_default()

    # Helper to get text width dynamically to align elements
    def get_tw(text, font):
        if hasattr(font, 'getbbox'):
            return font.getbbox(text)[2]
        elif hasattr(d, 'textsize'):
            return d.textsize(text, font=font)[0]
        else:
            return len(text) * 12

    def get_th(text, font):
        if hasattr(font, 'getbbox'):
            bb = font.getbbox(text)
            return bb[3] - bb[1]
        return 20

    potm_name = get_player_of_the_match(match) if match.current_innings_num == 2 else ""
    
    c_white = "#FFFFFF"
    c_score_bg = "#FFFFFF"
    _base_overs = getattr(match, 'original_format_overs', match.format_overs)
    if getattr(match, 'is_super_over', False):
        c_accent = "#FFD700" # Gold for Super Over
    elif _base_overs == 50:
        c_accent = "#39B54A" # Green for ODI
    elif _base_overs == 20:
        c_accent = "#F97316" # Orange for T20
    else:
        c_accent = "#00B4D8" # Cyan for Custom
    c_navy = "#0A0F24"   # Deep Navy Blue
    c_grid = "#E8E8E8"   # Faint Light Grey
    c_ball = c_accent    # Adaptive color based on format
    c_text_grey = "#777777"

    # Impact Player markers - names of players who came on as an impact sub
    impact_subs = {
        n for n in (getattr(match, "t1_impact_sub_name", None),
                    getattr(match, "t2_impact_sub_name", None)) if n
    }

    def draw_ip_badge(bx, name_y):
        """Small 'IP' badge marking a player who came on as an impact sub.
        Vertically centered on the name; returns the x-advance (badge width + gap)."""
        bw_px = get_tw("IP", font_small) + 8
        bh_px = get_th("IP", font_small) + 6
        by = name_y + (get_th("A", font_bold) - bh_px) // 2
        d.rounded_rectangle([(bx, by), (bx + bw_px, by + bh_px)], radius=3, fill=c_accent)
        d.text((bx + 4, by + 3), "IP", fill=c_white, font=font_small)
        return bw_px + 6

    # ---- Core layout & bars ----
    
    # Green Match Type Bar
    d.rectangle([(0, 110), (1200, 140)], fill=c_accent)
    
    # Upper Header (Batting Scores)
    d.rectangle([(0, 140), (1200, 220)], fill=c_navy)
    d.line([(600, 140), (600, 220)], fill=c_white, width=1) # Center Divider
    
    # Lower Header (Bowling)
    d.rectangle([(0, 470), (1200, 550)], fill=c_navy)
    d.line([(600, 470), (600, 550)], fill=c_white, width=1) # Center Divider

    # Footer
    d.rectangle([(0, 800), (1200, 850)], fill=c_accent)
    
    # ---- Grid system ----
    
    # Grid Backgrounds
    d.rectangle([(0, 220), (1200, 470)], fill=c_score_bg)
    d.rectangle([(0, 550), (1200, 800)], fill=c_score_bg)
    
    # Vertical Column Lines (Spanning both Upper and Lower Grids)
    for y_start, y_end in [(220, 470), (550, 800)]:
        d.line([(600, y_start), (600, y_end)], fill=c_grid, width=2) # Center line
        d.line([(420, y_start), (420, y_end)], fill=c_grid, width=2) # Left Col 1-2 border
        d.line([(510, y_start), (510, y_end)], fill=c_grid, width=2) # Left Col 2-3 border
        
        d.line([(960, y_start), (960, y_end)], fill=c_grid, width=2) # Right Col 4-5 border
        d.line([(1050, y_start), (1050, y_end)], fill=c_grid, width=2) # Right Col 5-6 border
        
    # Horizontal Row Lines (Upper Grid - Batting)
    for y in range(270, 471, 50): d.line([(0, y), (1200, y)], fill=c_grid, width=1)
        
    # Horizontal Row Lines (Lower Grid - Bowling)
    for y in range(600, 801, 50): d.line([(0, y), (1200, y)], fill=c_grid, width=1)
        
    # ---- Floating UI icons ----
    
    # Upper Icons (Bats)
    # Left box: perfectly flush with left edge, rounded on the right
    d.rounded_rectangle([(0, 140), (60, 220)], radius=15, fill=c_white)
    d.rectangle([(0, 140), (30, 220)], fill=c_white) # Squares off left edge
    # Left Bat
    d.line([(15, 195), (32, 177)], fill=c_accent, width=9) # Blade
    d.line([(32, 177), (40, 169)], fill=c_accent, width=3) # Handle
    d.ellipse([(38, 166), (44, 172)], fill=c_accent)       # Handle Knob
    
    # Right box: perfectly flush with right edge, rounded on the left
    d.rounded_rectangle([(1140, 140), (1200, 220)], radius=15, fill=c_white)
    d.rectangle([(1170, 140), (1200, 220)], fill=c_white) # Squares off right edge
    # Right Bat
    d.line([(1185, 195), (1168, 177)], fill=c_accent, width=9) # Blade
    d.line([(1168, 177), (1160, 169)], fill=c_accent, width=3) # Handle
    d.ellipse([(1156, 166), (1162, 172)], fill=c_accent)       # Handle Knob

    # Lower Icons (Balls)
    # Left box
    d.rounded_rectangle([(0, 470), (60, 550)], radius=15, fill=c_white)
    d.rectangle([(0, 470), (30, 550)], fill=c_white)
    # Left Ball
    d.ellipse([(15, 495), (45, 525)], fill=c_ball)
    d.line([(20, 502), (40, 518)], fill=c_white, width=2)
    d.line([(23, 498), (38, 510)], fill=c_white, width=1)
    d.line([(23, 510), (38, 522)], fill=c_white, width=1)
    
    # Right box
    d.rounded_rectangle([(1140, 470), (1200, 550)], radius=15, fill=c_white)
    d.rectangle([(1170, 470), (1200, 550)], fill=c_white)
    # Right Ball
    d.ellipse([(1155, 495), (1185, 525)], fill=c_ball)
    d.line([(1160, 502), (1180, 518)], fill=c_white, width=2)
    d.line([(1163, 498), (1178, 510)], fill=c_white, width=1)
    d.line([(1163, 510), (1178, 522)], fill=c_white, width=1)

    # ---- Data population ----
    
    # Top White Header (Teams & Logo)
    t1_name = match.innings1.batting_team['name'][:18].upper()
    d.text((300 - get_tw(t1_name, font_large)//2, 30), t1_name, fill=c_navy, font=font_large)

    if match.current_innings_num == 2 and match.innings2:
        t2_name = match.innings2.batting_team['name'][:18].upper()
    else:
        t2_name = match.innings1.bowling_team['name'][:18].upper()
    d.text((900 - get_tw(t2_name, font_large)//2, 30), t2_name, fill=c_navy, font=font_large)

    # Match number - top-right corner, small/unobtrusive
    _base_fmt = "odi" if _base_overs == 50 else "t20"
    _ctr_text = _format_match_no_label(_base_fmt)
    _ctr_w = get_tw(_ctr_text, font_micro)
    d.text((1195 - _ctr_w, 8), _ctr_text, fill=c_text_grey, font=font_micro)

    # Pitch & weather - top-left corner, mirrors the match number
    _cond_text = f"PITCH: {str(getattr(match, 'pitch', 'Flat')).upper()}  •  {str(getattr(match, 'weather', 'Clear')).upper()}"
    d.text((5, 8), _cond_text, fill=c_text_grey, font=font_micro)

    # Center Custom Logo (or Placeholder)
    try:
        logo_path = "assets/logo.png" if os.path.exists("assets/logo.png") else "assets/logo.jpg"
        logo_img = Image.open(logo_path).convert("RGBA")
        logo_img = logo_img.resize((90, 90), Image.Resampling.LANCZOS)
        
        # Create a circular mask to cut the square image
        mask = Image.new("L", (90, 90), 0)
        mask_draw = ImageDraw.Draw(mask)
        mask_draw.ellipse((0, 0, 90, 90), fill=255)
        
        img.paste(logo_img, (555, 10), mask)
        d.ellipse([(555, 10), (645, 100)], outline=c_grid, width=2)
    except:
        d.ellipse([(550, 15), (650, 105)], fill=c_white, outline=c_grid, width=3)
        d.text((600 - get_tw("LOGO", font_bold)//2, 45), "LOGO", fill=c_grid, font=font_bold)

    # Green Bar Match Type (Perfectly Center Aligned)
    if getattr(match, 'is_super_over', False):
        fmt_text = "SUPER OVER"
    else:
        _base = getattr(match, 'original_format_overs', match.format_overs)
        fmt = "ODI" if _base == 50 else "T20" if _base == 20 else "CUSTOM"
        fmt_text = f"{fmt} ({match.format_overs} OVERS)"
        
    left_text = "SIMULATION MATCH"
    dot_text = "•"
    
    d.text((600 - get_tw(dot_text, font_bold)//2, 113), dot_text, fill=c_navy, font=font_bold)
    d.text((585 - get_tw(left_text, font_bold), 113), left_text, fill=c_navy, font=font_bold)
    d.text((615, 113), fmt_text, fill=c_navy, font=font_bold)

    # Upper Navy Headers (Scores Only)
    s1_full = f"{match.innings1.total_runs}-{match.innings1.wickets}"
    d.text((300 - get_tw(s1_full, font_title)//2, 165), s1_full, fill=c_white, font=font_title)

    if match.current_innings_num == 2 and match.innings2:
        s2_full = f"{match.innings2.total_runs}-{match.innings2.wickets}"
    else:
        s2_full = "YET TO BAT"
    d.text((900 - get_tw(s2_full, font_title)//2, 165), s2_full, fill=c_white, font=font_title)

    def draw_batters(inn, offset_x):
        if not inn: return
    
        d.text((offset_x + 75, 235), "BATTER", fill=c_text_grey, font=font_small)
        d.text((offset_x + 465 - get_tw("R", font_small)//2, 235), "R", fill=c_text_grey, font=font_small)
        d.text((offset_x + 555 - get_tw("B", font_small)//2, 235), "B", fill=c_text_grey, font=font_small)
        
        active_batters = [b for b in inn.batting_stats.values() if b.balls_faced > 0 or b.dismissal != "not out"]
        top_b = sorted(active_batters, key=lambda x: x.runs_scored, reverse=True)[:4]
        for idx, b in enumerate(top_b):
            y = 285 + (idx * 50)
            name = b.profile['name'][:16].upper()

            d.text((offset_x + 75, y), name, fill=c_navy, font=font_bold)
            marker_x = offset_x + 75 + get_tw(name, font_bold) + 8

            if b.profile['name'] in impact_subs:
                marker_x += draw_ip_badge(marker_x, y)

            if potm_name == b.profile['name']:
                d.text((marker_x, y - 4), "★", fill="#FFD700", font=font_title)

            runs = str(b.runs_scored)
            if b.dismissal == "not out": runs += "*"
            d.text((offset_x + 465 - get_tw(runs, font_bold)//2, y), runs, fill=c_navy, font=font_bold)
            
            balls = str(b.balls_faced)
            d.text((offset_x + 555 - get_tw(balls, font_small)//2, y + 4), balls, fill=c_text_grey, font=font_small)

    draw_batters(match.innings1, 0) # Team 1 Batting
    
    draw_batters(match.innings2 if match.current_innings_num == 2 else None, 540) # Team 2 Batting

    # Lower Headers (Overs Played)
    o1_text = f"{match.innings1.total_balls // 6}.{match.innings1.total_balls % 6} OVERS"
    d.text((300 - get_tw(o1_text, font_title)//2, 495), o1_text, fill=c_white, font=font_title)

    if match.current_innings_num == 2 and match.innings2:
        o2_text = f"{match.innings2.total_balls // 6}.{match.innings2.total_balls % 6} OVERS"
    else:
        o2_text = "0.0 OVERS"
    d.text((900 - get_tw(o2_text, font_title)//2, 495), o2_text, fill=c_white, font=font_title)
    
    def draw_bowlers(inn, offset_x):
        if not inn: return
        
        d.text((offset_x + 75, 565), "BOWLER", fill=c_text_grey, font=font_small)
        d.text((offset_x + 465 - get_tw("W-R", font_small)//2, 565), "W-R", fill=c_text_grey, font=font_small)
        d.text((offset_x + 555 - get_tw("O", font_small)//2, 565), "O", fill=c_text_grey, font=font_small)
        
        active_bowlers = [b for b in inn.bowling_stats.values() if b.balls_bowled > 0]
        top_bowl = sorted(active_bowlers, key=lambda x: (x.wickets_taken, -x.runs_conceded), reverse=True)[:4]
        for idx, bowl in enumerate(top_bowl):
            y = 615 + (idx * 50)
            name = bowl.profile['name'][:16].upper()

            d.text((offset_x + 75, y), name, fill=c_navy, font=font_bold)
            marker_x = offset_x + 75 + get_tw(name, font_bold) + 8

            if bowl.profile['name'] in impact_subs:
                marker_x += draw_ip_badge(marker_x, y)

            if potm_name == bowl.profile['name']:
                d.text((marker_x, y - 4), "★", fill="#FFD700", font=font_title)

            wr = f"{bowl.wickets_taken}-{bowl.runs_conceded}"
            d.text((offset_x + 465 - get_tw(wr, font_bold)//2, y), wr, fill=c_navy, font=font_bold)
            
            bovers = f"{bowl.balls_bowled // 6}.{bowl.balls_bowled % 6}"
            d.text((offset_x + 555 - get_tw(bovers, font_small)//2, y + 4), bovers, fill=c_text_grey, font=font_small)

    draw_bowlers(match.innings1, 0) # Team 2 Bowling to Team 1
    
    draw_bowlers(match.innings2 if match.current_innings_num == 2 else None, 540) # Team 1 Bowling to Team 2

    if match.current_innings_num == 1:
        result_str = f"TARGET SET: {match.innings1.total_runs + 1} RUNS TO WIN"
    else:
        inn1 = match.innings1
        inn2 = match.innings2
        target = getattr(match, "target", inn1.total_runs + 1)
        max_w = _match_max_wickets(match)
        if inn2.total_runs >= target:
            result_str = f"{inn2.batting_team['name'].upper()} WON BY {max_w - inn2.wickets} WICKETS"
        elif inn2.total_runs == target - 1:
            result_str = "MATCH TIED"
        else:
            result_str = f"{inn1.batting_team['name'].upper()} WON BY {target - inn2.total_runs} RUNS"
            result_str = f"{inn1.batting_team['name'].upper()} WON BY {(target - 1) - inn2.total_runs} RUNS"
            
        if getattr(match, "dls_active", False):
            result_str += " (DLS)"
            
        if potm_name:
            result_str += f" • POTM: {potm_name.upper()}"
            
    d.text((600 - get_tw(result_str, font_title)//2, 810), result_str, fill=c_navy, font=font_title)
    
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    buf.seek(0)
    
    return buf

def extract_scoreboard_data(match: CricketMatch) -> dict:
    """Serialize all match display data needed to regenerate the scorecard image later."""
    theme = "Default"
    tourney = None
    if getattr(match, "tournament_server_id", None):
        tourney = next((t for t in DB_CACHE.get("tournaments", []) if t.get("server_id") == match.tournament_server_id), None)
        if tourney: theme = tourney.get("theme", "Default")

    def _team_logo(team_name):
        if not tourney: return None
        t = next((x for x in tourney.get("teams", []) if x["name"] == team_name), None)
        if not t: return None
        return t.get("logo_match") or t.get("logo_standings")

    potm = get_player_of_the_match(match)
    inn1 = match.innings1
    inn2 = match.innings2 if match.current_innings_num == 2 else None

    def _top_bat(inn):
        if not inn: return []
        active = [b for b in inn.batting_stats.values() if b.balls_faced > 0 or b.dismissal != "not out"]
        top = sorted(active, key=lambda x: x.runs_scored, reverse=True)[:4]
        return [{"name": b.profile["name"], "runs": b.runs_scored, "balls": b.balls_faced, "not_out": b.dismissal == "not out"} for b in top]

    def _top_bowl(inn):
        if not inn: return []
        active = [b for b in inn.bowling_stats.values() if b.balls_bowled > 0]
        top = sorted(active, key=lambda x: (x.wickets_taken, -x.runs_conceded), reverse=True)[:4]
        return [{"name": b.profile["name"], "wickets": b.wickets_taken, "runs": b.runs_conceded, "overs": f"{b.balls_bowled//6}.{b.balls_bowled%6}"} for b in top]

    # batting-first team is always t1 (shown on top in the scorecard)
    team1_bats_first = (match.team1["name"] == inn1.batting_team["name"])
    bat_first_team  = match.team1 if team1_bats_first else match.team2
    bat_second_team = match.team2 if team1_bats_first else match.team1
    t1_impact_attr  = "t1_impact_sub_name" if team1_bats_first else "t2_impact_sub_name"
    t2_impact_attr  = "t2_impact_sub_name" if team1_bats_first else "t1_impact_sub_name"

    target = getattr(match, "target", inn1.total_runs + 1)
    if inn2:
        max_w = _match_max_wickets(match)
        if inn2.total_runs >= target:
            result_str = f"{inn2.batting_team['name'].upper()} WON BY {max_w - inn2.wickets} WICKETS"
        elif inn2.total_runs == target - 1:
            result_str = "MATCH TIED"
        else:
            result_str = f"{inn1.batting_team['name'].upper()} WON BY {(target - 1) - inn2.total_runs} RUNS"
        if getattr(match, "dls_active", False):
            result_str += " (DLS)"
    else:
        result_str = f"TARGET SET: {inn1.total_runs + 1} RUNS"

    # Build round label from schedule entry
    _mid = getattr(match, "tournament_match_id", None)
    _round_label = ""
    _stadium = None
    if tourney and _mid:
        _m_sched = next((x for x in tourney.get("schedule", []) if x["match_id"] == _mid), None)
        if _m_sched:
            _round_label = _match_round_label(_m_sched)
            _stadium = _m_sched.get("stadium")

    return {
        "theme": theme,
        "tournament_type": tourney.get("tournament_type") if tourney else None,
        "toss_team": (match.team1["name"].upper() if getattr(match, "toss_winner", None) == match.p1_id
                      else match.team2["name"].upper() if getattr(match, "toss_winner", None) == match.p2_id
                      else None),
        "match_id": str(getattr(match, "tournament_match_id", "?")),
        "round_label": _round_label,
        "stadium": _stadium,
        "center_logo": tourney.get("scoreboard_logo") if tourney else None,
        "tourn_name": getattr(match, "tournament_name", "TOURNAMENT").upper(),
        "format_overs": getattr(match, "format_overs", 20),
        "result_str": result_str,
        "potm": potm if potm else None,
        "t1": {
            "name": inn1.batting_team["name"].upper(),
            "color": bat_first_team.get("color", "#6B7280"),
            "logo_emoji": _team_logo(inn1.batting_team["name"]),
            "runs": inn1.total_runs,
            "wickets": inn1.wickets,
            "balls": inn1.total_balls,
            "yet_to_bat": False,
            "batters": _top_bat(inn1),
            "bowlers": _top_bowl(inn1),
            "impact_sub": getattr(match, t1_impact_attr, None),
        },
        "t2": {
            "name": bat_second_team["name"].upper(),
            "color": bat_second_team.get("color", "#6B7280"),
            "logo_emoji": _team_logo(bat_second_team["name"]),
            "runs": inn2.total_runs if inn2 else 0,
            "wickets": inn2.wickets if inn2 else 0,
            "balls": inn2.total_balls if inn2 else 0,
            "yet_to_bat": inn2 is None,
            "batters": _top_bat(inn2),
            "bowlers": _top_bowl(inn2),
            "impact_sub": getattr(match, t2_impact_attr, None),
        },
    }


def extract_scorecard_players(match: CricketMatch) -> dict:
    """Minimal per-match data for scorecard regeneration + full text scorecard.
    Only stores what can't be derived from the existing tournament/result JSON.
    Uses short keys + arrays to keep the stored JSON as small as possible.
    Stores EVERY active batter (with dismissal text) and EVERY bowler so the
    `cv tournament match_scorecard` command can rebuild the exact end-of-innings
    text scorecard - not just the top-4 image summary. Lists stay sorted by
    runs / wickets so the image renderers (which take the first slots) are
    unchanged. Per-match size: ~1–1.5 KB -> 45 matches ≈ 50–70 KB in the bin.
    """
    potm = get_player_of_the_match(match)
    inn1 = match.innings1
    inn2 = match.innings2 if match.current_innings_num == 2 else None

    def _bat(inn):
        if not inn: return []
        # 7th element = batting-order position (index in the lineup) so the detailed text
        # scorecard can restore true batting order. The array itself stays runs-sorted so
        # the image renderers (which take the top slots) are unaffected.
        pos = {p["name"]: i for i, p in enumerate(inn.batting_team["players"])}
        active = [b for b in inn.batting_stats.values() if b.balls_faced > 0 or b.dismissal != "not out"]
        ordered = sorted(active, key=lambda x: x.runs_scored, reverse=True)
        return [[b.profile["name"], b.runs_scored, b.balls_faced, b.dismissal,
                 getattr(b, "fours", 0), getattr(b, "sixes", 0),
                 pos.get(b.profile["name"], 99)] for b in ordered]

    def _bowl(inn):
        if not inn: return []
        active = [b for b in inn.bowling_stats.values() if b.balls_bowled > 0]
        ordered = sorted(active, key=lambda x: (x.wickets_taken, -x.runs_conceded), reverse=True)
        return [[b.profile["name"], b.wickets_taken, b.runs_conceded, f"{b.balls_bowled//6}.{b.balls_bowled%6}",
                 getattr(b, "maidens", 0)] for b in ordered]

    def _extras(inn):
        if not inn: return None
        return [getattr(inn, "extras", 0), getattr(inn, "byes", 0), getattr(inn, "legbyes", 0),
                getattr(inn, "noballs", 0), getattr(inn, "wides", 0)]

    # bf=1 means m["team1"] batted first, bf=2 means m["team2"] batted first
    team1_bats_first = (match.team1["name"] == inn1.batting_team["name"])
    bf = 1 if team1_bats_first else 2
    t1_impact_attr = "t1_impact_sub_name" if team1_bats_first else "t2_impact_sub_name"
    t2_impact_attr = "t2_impact_sub_name" if team1_bats_first else "t1_impact_sub_name"

    target = getattr(match, "target", inn1.total_runs + 1)
    if inn2:
        max_w = _match_max_wickets(match)
        if getattr(match, "tiebreak_winner_name", None):
            rs = f"{match.tiebreak_winner_name.upper()} WON (SUPER OVER)"
        elif inn2.total_runs >= target:
            rs = f"{inn2.batting_team['name'].upper()} WON BY {max_w - inn2.wickets} WICKETS"
        elif inn2.total_runs == target - 1:
            rs = "MATCH TIED"
        else:
            rs = f"{inn1.batting_team['name'].upper()} WON BY {(target - 1) - inn2.total_runs} RUNS"
        if getattr(match, "dls_active", False): rs += " (DLS)"
    else:
        rs = f"TARGET SET: {inn1.total_runs + 1} RUNS"

    return {
        "rs": rs,
        "p":  potm,
        "bf": bf,
        "i1": getattr(match, t1_impact_attr, None),
        "i2": getattr(match, t2_impact_attr, None),
        "b1": _bat(inn1),   # batting-first team's batters
        "w1": _bowl(inn2),  # batting-first team's bowlers (bowled in inn2)
        "b2": _bat(inn2),   # batting-second team's batters
        "w2": _bowl(inn1),  # batting-second team's bowlers (bowled in inn1)
        "x1": _extras(inn1),  # [extras, byes, legbyes, noballs, wides] per innings
        "x2": _extras(inn2),  #   feeds the CCODI card's EXTRAS breakdown from storage
    }


def _match_round_label(m: dict) -> str:
    """Build a human-readable round label from a schedule match entry."""
    stage     = m.get("stage", "")
    group     = m.get("group", "")
    round_val = m.get("round", "")
    if stage == "group" and group:
        return f"Group {group}"
    if isinstance(round_val, int):
        return f"Round {round_val}"
    return str(round_val) if round_val else ""


def reconstruct_scorecard_data(tourney: dict, m: dict) -> dict:
    """Rebuild the full display dict from minimal stored data + existing tournament JSON.
    Returns None if no scorecard_players entry exists (old match or data missing).
    """
    r = m.get("result") or {}
    p = r.get("scorecard_players")
    if not p:
        return None
    t1_name = m["team1"]
    t2_name = m["team2"]
    t1_team = next((t for t in tourney.get("teams", []) if t["name"] == t1_name), {})
    t2_team = next((t for t in tourney.get("teams", []) if t["name"] == t2_name), {})

    def _bat(arrays):
        out = []
        for a in (arrays or []):
            d4 = a[3] if len(a) > 3 else "not out"
            if isinstance(d4, bool):
                # old format: 4th element was a not_out boolean (no dismissal text)
                not_out, dismissal = d4, ("not out" if d4 else "")
            else:
                dismissal = d4 or "not out"
                not_out = (dismissal == "not out")
            out.append({"name": a[0], "runs": a[1], "balls": a[2], "not_out": not_out, "dismissal": dismissal,
                        "fours": a[4] if len(a) > 4 else None, "sixes": a[5] if len(a) > 5 else None,
                        "order": a[6] if len(a) > 6 else None})
        return out
    def _bowl(arrays):
        return [{"name": a[0], "wickets": a[1], "runs": a[2], "overs": a[3],
                 "maidens": a[4] if len(a) > 4 else 0} for a in (arrays or [])]

    # bf=1 -> team1 batted first; bf=2 -> team2 batted first
    # result stores t1_*/t2_* keyed to m["team1"]/m["team2"], not batting order
    bf = p.get("bf", 1)
    if bf == 2:
        # team2 batted first -> swap for display
        top_name, top_team, top_r, top_w, top_b = t2_name, t2_team, r.get("t2_runs", 0), r.get("t2_wickets", 0), r.get("t2_balls", 0)
        bot_name, bot_team, bot_r, bot_w, bot_b = t1_name, t1_team, r.get("t1_runs", 0), r.get("t1_wickets", 0), r.get("t1_balls", 0)
    else:
        top_name, top_team, top_r, top_w, top_b = t1_name, t1_team, r.get("t1_runs", 0), r.get("t1_wickets", 0), r.get("t1_balls", 0)
        bot_name, bot_team, bot_r, bot_w, bot_b = t2_name, t2_team, r.get("t2_runs", 0), r.get("t2_wickets", 0), r.get("t2_balls", 0)

    return {
        "theme":           tourney.get("theme", "Default"),
        "tournament_type": tourney.get("tournament_type", "round_robin"),
        "match_id":        str(m["match_id"]),
        "round_label":     _match_round_label(m),
        "stadium":         m.get("stadium"),
        "center_logo":     tourney.get("scoreboard_logo"),
        "tourn_name":      tourney["name"].upper(),
        "format_overs":    r.get("format_overs", 20),
        "result_str":      p.get("rs", ""),
        "potm":            p.get("p"),
        "server_id":       tourney.get("server_id"),
        "t1": {
            "name":       top_name.upper(),
            "raw_name":   top_name,
            "color":      top_team.get("color", "#6B7280"),
            "logo_emoji": top_team.get("logo_match") or top_team.get("logo_standings"),
            "runs":       top_r,
            "wickets":    top_w,
            "balls":      top_b,
            "yet_to_bat": False,
            "batters":    _bat(p.get("b1")),
            "bowlers":    _bowl(p.get("w2")),
            "impact_sub": p.get("i1"),
            "extras":     p.get("x1"),
        },
        "t2": {
            "name":       bot_name.upper(),
            "raw_name":   bot_name,
            "color":      bot_team.get("color", "#6B7280"),
            "logo_emoji": bot_team.get("logo_match") or bot_team.get("logo_standings"),
            "runs":       bot_r,
            "wickets":    bot_w,
            "balls":      bot_b,
            "yet_to_bat": False,
            "batters":    _bat(p.get("b2")),
            "bowlers":    _bowl(p.get("w1")),
            "impact_sub": p.get("i2"),
            "extras":     p.get("x2"),
        },
    }


def build_stored_scorecard_embeds(data: dict) -> list:
    """Build the detailed text scorecard for a completed match - one embed per
    innings - from reconstructed match data. Mirrors the end-of-innings
    `render_full_scorecard_embed` so a stored match reads the same as it did live.
    Note: batters are listed in true batting order (restored from the stored lineup
    position), matching the live scorecard. Old matches (stored before the position
    field) fall back to their stored runs order and lack dismissal text.
    """
    embeds = []
    potm = data.get("potm")

    def _ov(balls):
        return f"{balls // 6}.{balls % 6}"

    def _side_embed(side, is_second):
        runs = side.get("runs", 0)
        wkts = side.get("wickets", 0)
        balls = side.get("balls", 0)
        emb = discord.Embed(
            title=f"📋 Full Scorecard: {side.get('name', '').title()}",
            color=discord.Color.gold(),
        )
        desc = ""
        if is_second and potm:
            desc += f"⭐ **Player of the Match:** {potm}\n\n"
        desc += f"**Total Score:** {runs}/{wkts} in {_ov(balls)} Overs\n"
        emb.description = desc

        b_text = "```text\nBATTER                  R    B    SR\n"
        # Restore true batting order (the stored array is runs-sorted for the image cards).
        # Old matches lack the position field -> stable sort keeps their original order.
        _bats = sorted(side.get("batters", []),
                       key=lambda x: x["order"] if x.get("order") is not None else 999)
        for b in _bats:
            bf = b.get("balls", 0)
            rs = b.get("runs", 0)
            sr = (rs / bf * 100) if bf else 0.0
            status = b.get("dismissal") or ("not out" if b.get("not_out") else "")
            b_text += f"{b['name'][:18]:<24}{rs:<5}{bf:<5}{sr:<5.1f}\n"
            b_text += f"  └ {status}\n"
        b_text += "```"

        bw_text = "```text\nBOWLER                  O    R    W    ECO\n"
        for bw in side.get("bowlers", []):
            ov = str(bw.get("overs", "0.0"))
            try:
                _w, _b = ov.split(".")
                bls = int(_w) * 6 + int(_b)
            except Exception:
                bls = 0
            rc = bw.get("runs", 0)
            eco = (rc / bls * 6) if bls else 0.0
            bw_text += f"{bw['name'][:18]:<24}{ov:<5}{rc:<5}{bw.get('wickets', 0):<5}{eco:<5.1f}\n"
        bw_text += "```"

        emb.add_field(name="Batting", value=b_text, inline=False)
        emb.add_field(name="Bowling", value=bw_text, inline=False)
        return emb

    t1 = data.get("t1") or {}
    t2 = data.get("t2") or {}
    if t1.get("batters") or t1.get("runs"):
        embeds.append(_side_embed(t1, False))
    if t2.get("batters") or t2.get("runs"):
        embeds.append(_side_embed(t2, True))
    return embeds
