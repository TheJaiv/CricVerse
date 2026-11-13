"""CCODI scorecard."""
import io
from PIL import Image, ImageDraw, ImageFont
from core.subscription_manager import DB_CACHE
from cricverse.models.match import CricketMatch, _match_max_wickets
from cricverse.render.embeds import get_player_of_the_match
from cricverse.render.scorecard import extract_scoreboard_data
from cricverse.render.emoji import _fetch_emoji_img
from cricverse.render.full_scorecard import generate_scorecard_from_data


def _ccodi_font(size, bold=True, italic=False):
    """CCODI scorecard font: DejaVu on the Linux host, Arial fallback locally."""
    variants = ([  # (path candidates) in preference order
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if bold else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf" if bold else "/System/Library/Fonts/Supplemental/Arial.ttf",
        "/Library/Fonts/Arial Bold.ttf" if bold else "/Library/Fonts/Arial.ttf",
    ])
    for p in variants:
        try:
            return ImageFont.truetype(p, size)
        except Exception:
            continue
    return ImageFont.load_default()


# CCODI scorecard layout (measured on assets/ccodi_scorecard.png, 1538×1022)
# One coordinate block per innings panel; edit the numbers here to nudge alignment.
_CCODI_PANELS = {
    1: {"flag_cy": 315, "name_cy": 398, "innings_cy": 438, "score_cy": 322,
        "overs_box": (290, 398, 500, 442), "overs_cy": 406,
        "extras_y": 484, "rr_y": 519, "bg": (2, 24, 96), "bat_y0": 279, "bowl_y0": 278},
    2: {"flag_cy": 653, "name_cy": 736, "innings_cy": 776, "score_cy": 660,
        "overs_box": (290, 736, 500, 780), "overs_cy": 744,
        "extras_y": 830, "rr_y": 865, "bg": (1, 65, 16), "bat_y0": 617, "bowl_y0": 623},
}
_CCODI_BAT_ROW_H = 41     # 5 batter rows (band ends at the EXTRAS/RR strip)
_CCODI_BOWL_ROW_H = 41    # 7 bowler rows seated in the template's baked grid cells (separators
                          # ~41px apart); first row aligns with batters, last sits at the RR line
_CCODI_LEFT_CX = 152     # centre of the flag / team-name / innings block
_CCODI_SCORE_CX = 393    # centre of the big total + overs block
_CCODI_FLAG_SZ = 108
_CCODI_EXTRAS_VX = 378   # x-start of the EXTRAS value (after the "EXTRAS" label ~x302-365)
_CCODI_RR_VX = 340       # x-start of the RR value (after the "RR" label ~x302-322)
# Column CENTRES, from the template grid separators - numbers are centre-aligned in
# each cell (matching the centred headers). Batters seps: 741,800,855,908,961,1020.
# Bowlers seps: 1205,1258,1309,1358,1408,1494. (name columns are left-aligned.)
_CCODI_BAT_COLS = {"name": 545, "R": 773, "B": 830, "4s": 884, "6s": 936, "SR": 995}
_CCODI_BOWL_COLS = {"name": 1040, "O": 1236, "M": 1284, "R": 1331, "W": 1381, "ECON": 1437}
_CCODI_ROW_H = 42


# Panel recolour boxes + the template's base fill hue (PIL HSV 0-255: blue≈170, green≈85).
_CCODI_RECOLOR = {
    1: {"box": (34, 216, 1504, 551), "hue_lo": 150, "hue_hi": 200},   # blue innings-1 panel
    2: {"box": (34, 555, 1504, 899), "hue_lo": 52, "hue_hi": 118},    # green innings-2 panel
}


def _ccodi_recolor_panel(img, box, hex_color, hue_lo, hue_hi):
    """Hue-shift a panel's SATURATED base-hue fill to the team's colour, leaving the
    crimson borders and stadium background untouched. Skips grey/undefined colours."""
    import colorsys
    from PIL import ImageChops
    try:
        r, g, b = (int(hex_color.lstrip("#")[i:i+2], 16) for i in (0, 2, 4))
    except Exception:
        return
    hh, ss, _vv = colorsys.rgb_to_hsv(r / 255, g / 255, b / 255)
    if ss < 0.22:            # grey / default colour -> keep the template panel as-is
        return
    target_h = int(hh * 255)
    region = img.crop(box).convert("HSV")
    h, s, v = region.split()
    satmask = s.point(lambda p: 255 if p > 55 else 0)
    huemask = h.point(lambda p: 255 if hue_lo <= p <= hue_hi else 0)
    mask = ImageChops.multiply(satmask, huemask)
    h = Image.composite(Image.new("L", region.size, target_h), h, mask)
    img.paste(Image.merge("HSV", (h, s, v)).convert("RGB"), (box[0], box[1]))


def generate_ccodi_scorecard(match: CricketMatch) -> io.BytesIO:
    """CCODI-branded ODI scorecard onto assets/ccodi_scorecard.png from the live match
    (full 4s/6s/econ + extras breakdown). Panels tint to each team's colour."""
    img = Image.open("assets/ccodi_scorecard.png").convert("RGB")
    d = ImageDraw.Draw(img)
    f_name = _ccodi_font(28); f_score = _ccodi_font(52); f_overs = _ccodi_font(22, italic=True)
    f_inns = _ccodi_font(18); f_row = _ccodi_font(20, bold=False); f_rowb = _ccodi_font(21)
    f_bowl = _ccodi_font(19, bold=False); f_bowlb = _ccodi_font(20)   # 7-row bowler table (taller band)
    f_ext = _ccodi_font(19, bold=False); f_res = _ccodi_font(38)
    WHITE = "#FFFFFF"; DIM = "#C9D4F0"; GDIM = "#CDE8D2"

    def _rt(x, y, s, font, fill=WHITE):
        d.text((x - font.getbbox(str(s))[2], y), str(s), font=font, fill=fill)
    def _ct(cx, y, s, font, fill=WHITE):
        d.text((cx - font.getbbox(str(s))[2] / 2, y), str(s), font=font, fill=fill)

    # Team logo/colour lookup (the match's team dicts carry no logos -> read the tourney).
    tourney = None
    if getattr(match, "tournament_server_id", None):
        tourney = next((t for t in DB_CACHE.get("tournaments", []) if t.get("server_id") == match.tournament_server_id), None)
    def _team_meta(name):
        if not tourney: return None, "#334155"
        t = next((x for x in tourney.get("teams", []) if x["name"] == name), None)
        if not t: return None, "#334155"
        return (t.get("logo_match") or t.get("logo_standings")), t.get("color", "#334155")

    inns = [match.innings1]
    if match.current_innings_num == 2 and match.innings2:
        inns.append(match.innings2)

    # Tint each panel to its team's colour (before any text is drawn).
    for idx, inn in enumerate(inns, 1):
        _, colr = _team_meta(inn.batting_team["name"])
        RC = _CCODI_RECOLOR[idx]
        _ccodi_recolor_panel(img, RC["box"], colr, RC["hue_lo"], RC["hue_hi"])

    for idx, inn in enumerate(inns, 1):
        P = _CCODI_PANELS[idx]
        dim = DIM if idx == 1 else GDIM
        tname = inn.batting_team["name"]
        logo, colr = _team_meta(tname)

        # far-left block: flag/emoji · team name · INNINGS n
        sz = _CCODI_FLAG_SZ
        x0, y0 = int(_CCODI_LEFT_CX - sz / 2), int(P["flag_cy"] - sz / 2)
        crest = None
        try:
            crest = _fetch_emoji_img(logo, sz) if logo else None
        except Exception:
            crest = None
        if crest:
            img.paste(crest, (x0, y0), crest)
        else:
            try: fill = tuple(int(colr.lstrip("#")[i:i+2], 16) for i in (0, 2, 4))
            except Exception: fill = (51, 65, 85)
            d.rounded_rectangle([(x0, y0), (x0 + sz, y0 + sz)], radius=12, fill=fill)
            _ct(_CCODI_LEFT_CX, P["flag_cy"] - 18, tname[:3].upper(), f_name)
        _ct(_CCODI_LEFT_CX, P["name_cy"], tname.upper()[:14], f_name)
        _ct(_CCODI_LEFT_CX, P["innings_cy"], f"INNINGS {idx}", f_inns, dim)

        # middle: big total + overs (cover the template's placeholder, redraw)
        _ct(_CCODI_SCORE_CX, P["score_cy"], f"{inn.total_runs}/{inn.wickets}", f_score)
        overs = f"{inn.total_balls // 6}.{inn.total_balls % 6}"
        bx = P["overs_box"]
        d.rectangle(bx, fill=img.getpixel((bx[0] - 6, bx[1] - 4)))   # cover placeholder w/ tinted panel
        _ct(_CCODI_SCORE_CX, P["overs_cy"], f"{overs} OVERS", f_overs)

        # EXTRAS (with breakdown) + RR
        extras = getattr(inn, "extras", 0)
        byes = getattr(inn, "byes", 0); lb = getattr(inn, "legbyes", 0)
        nb = getattr(inn, "noballs", 0); wd = getattr(inn, "wides", 0)
        ext_txt = f"{extras}  (B {byes}, LB {lb}, NB {nb}, WD {wd})"
        d.text((_CCODI_EXTRAS_VX, P["extras_y"]), ext_txt, font=f_ext, fill=dim)
        rr = (inn.total_runs / inn.total_balls * 6) if inn.total_balls else 0.0
        d.text((_CCODI_RR_VX, P["rr_y"]), f"{rr:.2f}", font=f_ext, fill=dim)

        def _fit(s, font, maxw):   # truncate a name to fit a column width
            if font.getbbox(s)[2] <= maxw:
                return s
            while s and font.getbbox(s + "…")[2] > maxw:
                s = s[:-1]
            return s + "…"

        # batters: top 5 by runs, centred numbers, integer SR
        bats = sorted([b for b in inn.batting_stats.values() if b.balls_faced > 0 or b.dismissal != "not out"],
                      key=lambda x: x.runs_scored, reverse=True)[:5]
        y = P["bat_y0"]; C = _CCODI_BAT_COLS
        for b in bats:
            sr = (b.runs_scored / b.balls_faced * 100) if b.balls_faced else 0.0
            star = "*" if b.dismissal == "not out" else ""
            d.text((C["name"], y), _fit(f"{b.profile['name']}{star}", f_row, 190), font=f_row, fill=WHITE)
            _ct(C["R"], y, b.runs_scored, f_rowb)
            _ct(C["B"], y, b.balls_faced, f_row, dim)
            _ct(C["4s"], y, getattr(b, "fours", 0), f_row, dim)
            _ct(C["6s"], y, getattr(b, "sixes", 0), f_row, dim)
            _ct(C["SR"], y, f"{sr:.0f}", f_row, dim)
            y += _CCODI_BAT_ROW_H

        # bowlers: top 7 by wickets, tighter rows, smaller font
        bowls = sorted([b for b in inn.bowling_stats.values() if b.balls_bowled > 0],
                       key=lambda x: (x.wickets_taken, -x.runs_conceded), reverse=True)[:7]
        y = P["bowl_y0"]; C = _CCODI_BOWL_COLS
        for b in bowls:
            ov = f"{b.balls_bowled // 6}.{b.balls_bowled % 6}"
            econ = (b.runs_conceded / b.balls_bowled * 6) if b.balls_bowled else 0.0
            d.text((C["name"], y), _fit(b.profile["name"], f_bowl, 155), font=f_bowl, fill=WHITE)
            _ct(C["O"], y, ov, f_bowl, dim)
            _ct(C["M"], y, getattr(b, "maidens", 0), f_bowl, dim)
            _ct(C["R"], y, b.runs_conceded, f_bowl, dim)
            _ct(C["W"], y, b.wickets_taken, f_bowlb)
            _ct(C["ECON"], y, f"{econ:.2f}", f_bowl, dim)
            y += _CCODI_BOWL_ROW_H

    # result banner + POTM (bottom ribbon, y≈918-992) - only once the chase is done
    if len(inns) == 2:
        i1, i2 = match.innings1, match.innings2
        target = getattr(match, "target", i1.total_runs + 1)
        mw = _match_max_wickets(match)
        if getattr(match, "tiebreak_winner_name", None):
            res = f"{match.tiebreak_winner_name.upper()} WON (SUPER OVER)"
        elif i2.total_runs >= target:
            res = f"{i2.batting_team['name'].upper()} WON BY {mw - i2.wickets} WICKETS"
        elif i2.total_runs == target - 1:
            res = "MATCH TIED"
        else:
            res = f"{i1.batting_team['name'].upper()} WON BY {(target - 1) - i2.total_runs} RUNS"

        def _ctv(cx, cy, s, font, fill=WHITE):   # centred on BOTH axes (ribbon layout)
            bb = font.getbbox(str(s))
            d.text((cx - bb[2] / 2, cy - (bb[3] + bb[1]) / 2), str(s), font=font, fill=fill)

        potm = getattr(match, "_potm_name", None)
        if potm is None:
            try:
                potm = get_player_of_the_match(match)
            except Exception:
                potm = None
        if potm:
            _ctv(769, 942, res, _ccodi_font(34))
            _ctv(769, 977, f"PLAYER OF THE MATCH  •  {str(potm).upper()}", _ccodi_font(19), (240, 194, 66))
        else:
            _ctv(769, 955, res, f_res)   # no POTM -> single line, dead-centre of the ribbon

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    buf.seek(0)
    return buf


def generate_tournament_score_image(match: CricketMatch) -> io.BytesIO:
    # CCODI / TBECS have their own branded templates rendered straight from the match.
    if getattr(match, "tournament_type", None) == "ccodi":
        try:
            return generate_ccodi_scorecard(match)
        except Exception as _e:
            print(f"CCODI scorecard render failed, using generic: {_e}")
    if getattr(match, "tournament_type", None) == "tbecs":
        try:
            buf = generate_tbecs_scorecard(match)
            match._tbecs_card_ok = True   # log/gallery channels post ONLY the branded card
            return buf
        except Exception as _e:
            print(f"TBECS scorecard render failed, using generic: {_e}")
            match._tbecs_card_ok = False
    return generate_scorecard_from_data(extract_scoreboard_data(match))


def generate_ccodi_scorecard_from_data(data: dict):
    """Rebuild a match-like object from STORED scorecard data (reconstruct_scorecard_data)
    and render the CCODI template - so `cvt match_scorecard` / `post_scorecards` show the
    branded card, not the generic one. Returns None for matches stored before the CCODI
    fields (no 4s/6s) - those keep the generic card rather than showing wrong zeros."""
    from types import SimpleNamespace as _NS
    t1, t2 = data.get("t1"), data.get("t2")
    if not t1 or not t2 or not t1.get("batters") or not t2.get("batters"):
        return None
    if all(b.get("fours") is None for b in t1["batters"] + t2["batters"]):
        return None   # pre-CCODI storage -> fall back to the generic card

    def _inn(td):
        bats = {}
        for b in td.get("batters", []):
            dis = b.get("dismissal") or ("not out" if b.get("not_out") else "c. Fielder")
            bats[b["name"]] = _NS(runs_scored=b["runs"], balls_faced=b["balls"],
                                  fours=b.get("fours") or 0, sixes=b.get("sixes") or 0,
                                  dismissal=dis, profile={"name": b["name"]})
        bowls = {}
        for w in td.get("bowlers", []):
            parts = str(w.get("overs", "0.0")).split(".")
            balls = int(parts[0]) * 6 + (int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 0)
            bowls[w["name"]] = _NS(balls_bowled=balls, runs_conceded=w["runs"],
                                   wickets_taken=w["wickets"], maidens=w.get("maidens") or 0,
                                   profile={"name": w["name"]})
        ex = td.get("extras") or [0, 0, 0, 0, 0]
        return _NS(batting_team={"name": td.get("raw_name") or td["name"]},
                   total_runs=td["runs"], wickets=td["wickets"], total_balls=td.get("balls") or 0,
                   extras=ex[0], byes=ex[1], legbyes=ex[2], noballs=ex[3], wides=ex[4],
                   batting_stats=bats, bowling_stats=bowls)

    rs = data.get("result_str") or ""
    tiebreak = rs.split(" WON")[0].strip() if "(SUPER OVER)" in rs else None
    m = _NS(tournament_server_id=data.get("server_id"), tournament_type="ccodi",
            innings1=_inn(t1), innings2=_inn(t2), current_innings_num=2,
            target=t1["runs"] + 1, tiebreak_winner_name=tiebreak,
            _potm_name=data.get("potm"))
    return generate_ccodi_scorecard(m)


def _bind_later_names():
    """Called by cricverse/__init__.py once every module has loaded: these
    names are defined in modules later in the load order."""
    global generate_tbecs_scorecard
    from cricverse.render.tbecs import generate_tbecs_scorecard
