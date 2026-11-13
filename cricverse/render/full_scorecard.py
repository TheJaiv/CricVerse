"""The main scorecard image."""
import io
import os
from PIL import Image, ImageDraw, ImageFont
import math
from league.tournament_manager import event_theme_key
from cricverse.render.emoji import _fetch_emoji_img
from cricverse.render.themes import (
    generate_acl_match_summary, generate_ica_match_summary, generate_t20wc_scorecard,
)



def generate_scorecard_from_data(data: dict) -> io.BytesIO:
    """Generate a scorecard image from pre-serialized match display data."""
    # Themed template packs first: an explicit theme wins, else the tournament type's own.
    _theme = event_theme_key(data.get("theme"), data.get("tournament_type"))
    if _theme:
        try:
            return (generate_ica_match_summary if _theme == "ica" else generate_acl_match_summary)(data)
        except Exception as e:
            print(f"{_theme.upper()} match-summary render failed, using default scorecard: {e}")
    if data.get("tournament_type") == "t20_world_cup" or data.get("theme") == "T20 World Cup":
        try:
            return generate_t20wc_scorecard(data)
        except Exception as _e:
            print(f"T20 WC scorecard error: {_e}. Falling back to default.")

    theme      = data.get("theme", "Default")
    t1_data    = data["t1"]
    t2_data    = data["t2"]
    potm       = data.get("potm")
    match_id   = str(data.get("match_id", "?"))
    tourn_name = data.get("tourn_name", "TOURNAMENT")
    result_str = data.get("result_str", "")
    format_overs = data.get("format_overs", 20)

    if theme == "Crimson Cricket":
        try:
            # Layout
            _W, _H       = 1200, 720
            _H_HDR       = 130
            _H_BAR       = 65
            _H_STATS     = 200
            _H_BOT       = 60
            _SCORE_PANEL = 260

            # Colors
            _GRAD_L = (13, 0, 0)
            _GRAD_M = (107, 13, 18)
            _GRAD_R = (196, 75, 26)
            _C_PANEL     = (10, 15, 36)
            _C_SCORE     = "#00D4FF"
            _C_EVEN      = (250, 250, 250)
            _C_ODD       = (241, 241, 241)
            _C_DIV       = (215, 215, 215)
            _C_HDR       = "#999999"
            _C_NAME      = "#111111"
            _C_MAIN      = "#111111"
            _C_SUB       = "#666666"
            _C_WHITE     = "#FFFFFF"
            _C_GOLD      = (255, 215, 0)

            # Canvas
            img = Image.new("RGB", (_W, _H), "#FFFFFF")
            d   = ImageDraw.Draw(img)

            # Fonts
            _fbd = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
            _frg = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
            try:
                _fHUGE  = ImageFont.truetype(_fbd, 46)
                _fTRN   = ImageFont.truetype(_fbd, 22)
                _fMTCH  = ImageFont.truetype(_fbd, 16)
                _fTEAM  = ImageFont.truetype(_fbd, 26)
                _fSCORE = ImageFont.truetype(_fbd, 36)
                _fOVR   = ImageFont.truetype(_frg, 13)
                _fCOL   = ImageFont.truetype(_fbd, 14)
                _fNAME  = ImageFont.truetype(_fbd, 19)
                _fRUNS  = ImageFont.truetype(_fbd, 22)
                _fBALLS = ImageFont.truetype(_fbd, 16)
                _fBOT   = ImageFont.truetype(_fbd, 20)
            except:
                _fHUGE = _fTRN = _fMTCH = _fTEAM = _fSCORE = _fOVR = _fCOL = \
                _fNAME = _fRUNS = _fBALLS = _fBOT = ImageFont.load_default()

            # Helpers
            def _tw(text, font):
                if hasattr(font, 'getbbox'): return font.getbbox(text)[2]
                return len(text) * 10

            def _th(font):
                if hasattr(font, 'getbbox'):
                    bb = font.getbbox("Ag")
                    return bb[3] - bb[1]
                return 14

            def _hex(h):
                h = h.lstrip('#')
                return tuple(int(h[i:i+2], 16) for i in (0, 2, 4))

            def _lerp(a, b, t):
                return tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(3))

            def _star(cx, cy, size):
                outer, inner = size, size * 0.42
                pts = []
                for i in range(10):
                    angle = math.pi * i / 5 - math.pi / 2
                    r = outer if i % 2 == 0 else inner
                    pts.append((cx + r * math.cos(angle), cy + r * math.sin(angle)))
                d.polygon(pts, fill=_C_GOLD)

            # 1. Gradient header
            for x in range(_W):
                t = x / (_W - 1)
                col = _lerp(_GRAD_L, _GRAD_M, t * 2) if t < 0.5 else _lerp(_GRAD_M, _GRAD_R, (t - 0.5) * 2)
                d.line([(x, 0), (x, _H_HDR)], fill=col)

            ms_y = 22
            d.text((40, ms_y), "MATCH SUMMARY", fill=_C_WHITE, font=_fHUGE)
            d.text((44, ms_y + _th(_fHUGE) + 8), f"MATCH {match_id}", fill="#BBBBBB", font=_fMTCH)

            t_tw = _tw(tourn_name, _fTRN)
            pad  = 18
            bx1  = _W - t_tw - pad * 2 - 30;  bx2 = _W - 30
            by1  = 30;                          by2 = by1 + _th(_fTRN) + pad * 2
            d.rounded_rectangle([(bx1, by1), (bx2, by2)], radius=10, fill=(18, 4, 6))
            d.rounded_rectangle([(bx1, by1), (bx2, by2)], radius=10, outline=(196, 75, 26), width=2)
            d.text((bx1 + pad, by1 + pad), tourn_name, fill=_C_GOLD, font=_fTRN)

            # 2. Team section
            _HALF       = _W // 2
            _BN_X       = 30
            _BR_X       = 455
            _BB_X       = 535
            _WN_X       = _HALF + 20
            _WR_X       = _HALF + 400
            _WO_X       = _HALF + 490

            def _draw_team(y_top, td):
                bar_bot = y_top + _H_BAR
                tc = _hex(td.get("color", "#6B7280"))

                d.rectangle([(0, y_top), (_W - _SCORE_PANEL, bar_bot)], fill=tc)
                d.rectangle([(_W - _SCORE_PANEL, y_top), (_W, bar_bot)], fill=_C_PANEL)

                d.text((30, y_top + (_H_BAR - _th(_fTEAM)) // 2), td["name"], fill=_C_WHITE, font=_fTEAM)

                _b = td.get("balls", 0)
                if td.get("yet_to_bat") or _b == 0:
                    _ov_str = str(format_overs)
                elif _b % 6 == 0:
                    _ov_str = str(_b // 6)
                else:
                    _ov_str = f"{_b // 6}.{_b % 6}"
                ovr = f"OVERS  {_ov_str}"
                d.text((_W - _SCORE_PANEL + (_SCORE_PANEL - _tw(ovr, _fOVR)) // 2, y_top + 6),
                       ovr, fill="#AAAAAA", font=_fOVR)

                if td["yet_to_bat"]:
                    ytb = "YET TO BAT"
                    d.text((_W - _SCORE_PANEL + (_SCORE_PANEL - _tw(ytb, _fMTCH)) // 2,
                            y_top + (_H_BAR - _th(_fMTCH)) // 2 + 6), ytb, fill="#AAAAAA", font=_fMTCH)
                else:
                    sc = f"{td['runs']}-{td['wickets']}"
                    d.text((_W - _SCORE_PANEL + (_SCORE_PANEL - _tw(sc, _fSCORE)) // 2,
                            y_top + _H_BAR - _th(_fSCORE) - 6), sc, fill=_C_SCORE, font=_fSCORE)

                sy1 = bar_bot
                sy2 = sy1 + _H_STATS
                d.rectangle([(0, sy1), (_W, sy2)], fill=_C_EVEN)
                d.line([(_HALF, sy1), (_HALF, sy2)], fill=_C_DIV, width=2)

                hdr_y = sy1 + 10
                d.text((_BN_X, hdr_y), "BATTER", fill=_C_HDR, font=_fCOL)
                d.text((_BR_X - _tw("R",   _fCOL) // 2, hdr_y), "R",   fill=_C_HDR, font=_fCOL)
                d.text((_BB_X - _tw("B",   _fCOL) // 2, hdr_y), "B",   fill=_C_HDR, font=_fCOL)
                d.text((_WN_X, hdr_y), "BOWLER", fill=_C_HDR, font=_fCOL)
                d.text((_WR_X - _tw("W-R", _fCOL) // 2, hdr_y), "W-R", fill=_C_HDR, font=_fCOL)
                d.text((_WO_X - _tw("O",   _fCOL) // 2, hdr_y), "O",   fill=_C_HDR, font=_fCOL)

                row_top = hdr_y + _th(_fCOL) + 8
                d.line([(0, row_top), (_W, row_top)], fill=_C_DIV, width=1)
                row_h = (sy2 - row_top) // 4

                for i in range(4):
                    ry  = row_top + i * row_h
                    mid = ry + row_h // 2
                    bg  = _C_ODD if i % 2 == 1 else _C_EVEN
                    d.rectangle([(0, ry), (_HALF - 1, ry + row_h)], fill=bg)
                    d.rectangle([(_HALF + 1, ry), (_W, ry + row_h)], fill=bg)
                    d.line([(0, ry + row_h), (_W, ry + row_h)], fill=_C_DIV, width=1)

                    n_y = mid - _th(_fNAME)  // 2
                    r_y = mid - _th(_fRUNS)  // 2
                    b_y = mid - _th(_fBALLS) // 2 + 2

                    def _ip_badge(bx, bmid):
                        bw_px = _tw("IP", _fCOL) + 8
                        bh_px = _th(_fCOL) + 4
                        by_px = bmid - bh_px // 2
                        d.rounded_rectangle([(bx, by_px), (bx + bw_px, by_px + bh_px)],
                                            radius=3, fill=(196, 75, 26))
                        d.text((bx + 4, by_px + 2), "IP", fill=_C_WHITE, font=_fCOL)
                        return bw_px + 6

                    ip_name = (td.get("impact_sub") or "").upper()

                    if i < len(td["batters"]):
                        b  = td["batters"][i]
                        nm = b["name"][:16].upper()
                        d.text((_BN_X, n_y), nm, fill=_C_NAME, font=_fNAME)
                        _off = _BN_X + _tw(nm, _fNAME) + 8
                        if ip_name and b["name"].upper() == ip_name:
                            _off += _ip_badge(_off, mid)
                        if potm and b["name"].upper() == potm.upper():
                            _star(_off + 9, mid, 9)
                        rs = f"{b['runs']}{'*' if b.get('not_out') else ''}"
                        d.text((_BR_X - _tw(rs, _fRUNS) // 2, r_y), rs, fill=_C_MAIN, font=_fRUNS)
                        d.text((_BB_X - _tw(str(b["balls"]), _fBALLS) // 2, b_y),
                               str(b["balls"]), fill=_C_SUB, font=_fBALLS)

                    if i < len(td["bowlers"]):
                        bw = td["bowlers"][i]
                        nm = bw["name"][:16].upper()
                        d.text((_WN_X, n_y), nm, fill=_C_NAME, font=_fNAME)
                        _off = _WN_X + _tw(nm, _fNAME) + 8
                        if ip_name and bw["name"].upper() == ip_name:
                            _off += _ip_badge(_off, mid)
                        if potm and bw["name"].upper() == potm.upper():
                            _star(_off + 9, mid, 9)
                        wr = f"{bw['wickets']}-{bw['runs']}"
                        d.text((_WR_X - _tw(wr, _fRUNS) // 2, r_y), wr, fill=_C_MAIN, font=_fRUNS)
                        d.text((_WO_X - _tw(bw["overs"], _fBALLS) // 2, b_y),
                               bw["overs"], fill=_C_SUB, font=_fBALLS)

            _draw_team(_H_HDR,                  t1_data)
            _draw_team(_H_HDR + _H_BAR + _H_STATS, t2_data)

            # 3. Bottom bar
            bot_y = _H - _H_BOT
            d.rectangle([(0, bot_y), (_W, _H)], fill=_C_PANEL)

            sep       = "   •   "
            star_gap  = 26
            potm_tail = f"{potm.upper()}  (POTM)" if potm else ""
            full_w    = _tw(result_str, _fBOT)
            if potm:
                full_w += _tw(sep, _fBOT) + star_gap + _tw(potm_tail, _fBOT)

            cx = (_W - full_w) // 2
            cy = bot_y + (_H_BOT - _th(_fBOT)) // 2
            d.text((cx, cy), result_str, fill=_C_WHITE, font=_fBOT)
            cx += _tw(result_str, _fBOT)
            if potm:
                d.text((cx, cy), sep, fill=_C_WHITE, font=_fBOT)
                cx += _tw(sep, _fBOT)
                _star(cx + 9, cy + _th(_fBOT) // 2, 9)
                cx += star_gap
                d.text((cx, cy), potm_tail, fill=_C_WHITE, font=_fBOT)

            buf = io.BytesIO()
            img.save(buf, format="PNG")
            buf.seek(0)
            return buf
        except Exception as e:
            print(f"Crimson Cricket scoreboard error: {e}. Falling back to default.")
            pass

    # Default "broadcast" scoreboard
    # Side-by-side two-team layout: white header (team names + crests +
    # centre logo), format bar, split score band, batter grids, bowler
    # grids, then a navy result/POTM footer. Left column = batting-first
    # team (t1) + the bowlers who bowled to it; right column = t2.
    W, H = 1200, 782
    img = Image.new("RGB", (W, H), "#FFFFFF")
    d   = ImageDraw.Draw(img)

    # Fonts - prefer bundled DejaVu (Linux host), fall back to macOS/Windows,
    # then PIL's default so a missing font never crashes the render.
    def _font(size, bold=True):
        cands = ([
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
            "/Library/Fonts/Arial Bold.ttf",
            "C:/Windows/Fonts/arialbd.ttf",
        ] if bold else [
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            "/System/Library/Fonts/Supplemental/Arial.ttf",
            "/Library/Fonts/Arial.ttf",
            "C:/Windows/Fonts/arial.ttf",
        ])
        for p in cands:
            try: return ImageFont.truetype(p, size)
            except Exception: continue
        return ImageFont.load_default()

    f_name   = _font(42)   # team names in the header
    f_score  = _font(46)   # big score
    f_bar    = _font(22)   # format bar
    f_ovr    = _font(16, bold=False)
    f_col    = _font(16)   # column headers
    f_player = _font(22)   # batter/bowler names
    f_runs   = _font(22)
    f_balls  = _font(17, bold=False)
    f_foot   = _font(24)
    f_micro  = _font(15, bold=False)

    def get_tw(text, font):
        if hasattr(font, 'getbbox'): return font.getbbox(text)[2]
        return len(text) * 12

    def _th(font):
        if hasattr(font, 'getbbox'):
            bb = font.getbbox("Ag"); return bb[3] - bb[1]
        return 14

    def _hex(h, default="#6B7280"):
        h = (h or default).lstrip("#")
        try: return tuple(int(h[i:i+2], 16) for i in (0, 2, 4))
        except Exception: return (107, 114, 128)

    c_navy  = "#0A0F24"
    c_white = "#FFFFFF"
    c_grid  = "#E6E8EC"
    c_alt   = "#F4F5F7"
    c_grey  = "#8A94A6"
    c_gold  = "#FFD54A"
    tc1 = _hex(t1_data.get("color"))
    tc2 = _hex(t2_data.get("color"))
    c_navy_rgb = _hex(c_navy)
    c_gold_rgb = _hex(c_gold)

    # Colour + gradient helpers
    def _lerp(a, b, t):
        return tuple(int(a[k] + (b[k] - a[k]) * t) for k in range(3))

    def _darken(rgb, f=0.62):
        return tuple(int(c * f) for c in rgb)

    def _lighten(rgb, f=0.35):
        return tuple(int(c + (255 - c) * f) for c in rgb)

    def _vgrad(x0, y0, x1, y1, top_rgb, bot_rgb):
        h = max(1, y1 - y0)
        for i in range(h):
            d.line([(x0, y0 + i), (x1, y0 + i)], fill=_lerp(top_rgb, bot_rgb, i / h))

    def _hgrad(x0, y0, x1, y1, l_rgb, r_rgb):
        w = max(1, x1 - x0)
        for i in range(w):
            d.line([(x0 + i, y0), (x0 + i, y1)], fill=_lerp(l_rgb, r_rgb, i / w))

    def _star(cx, cy, size, fill=c_gold):
        pts = []
        for i in range(10):
            ang = math.pi * i / 5 - math.pi / 2
            r = size if i % 2 == 0 else size * 0.42
            pts.append((cx + r * math.cos(ang), cy + r * math.sin(ang)))
        d.polygon(pts, fill=fill)

    def _paste_logo(emoji_str, cx, cy, size, fallback_color, fallback_text):
        """Paste a team crest centred at (cx, cy); draw a colour-disc
        placeholder with initials when no logo image is available."""
        logo = None
        try:
            logo = _fetch_emoji_img(emoji_str, size) if emoji_str else None
        except Exception:
            logo = None
        x0, y0 = int(cx - size / 2), int(cy - size / 2)
        if logo:
            img.paste(logo, (x0, y0), logo)
        else:
            d.ellipse([(x0, y0), (x0 + size, y0 + size)], fill=fallback_color)
            ini = fallback_text[:3].upper()
            d.text((cx - get_tw(ini, f_col) / 2, cy - _th(f_col) / 2), ini, fill=c_white, font=f_col)

    HALF = W // 2

    # 1. Header: soft vertical-gradient bg + crests, names, centre logo
    HDR_H, HDR_MID, LOGO_SZ = 126, 63, 78
    _vgrad(0, 0, W, HDR_H, (255, 255, 255), (243, 245, 248))

    _paste_logo(t1_data.get("logo_emoji"), 88, HDR_MID, LOGO_SZ, tc1, t1_data["name"])
    _paste_logo(t2_data.get("logo_emoji"), W - 88, HDR_MID, LOGO_SZ, tc2, t2_data["name"])

    n1 = t1_data["name"][:16].upper()
    d.text((150, HDR_MID - _th(f_name) // 2 - 4), n1, fill=c_navy, font=f_name)
    n2 = t2_data["name"][:16].upper()
    d.text((W - 150 - get_tw(n2, f_name), HDR_MID - _th(f_name) // 2 - 4), n2, fill=c_navy, font=f_name)

    # Centre logo: a tournament-set custom logo if present, else the CricVerse default.
    _center = data.get("center_logo")
    _logo = None
    try:
        if _center:
            _logo = _fetch_emoji_img(_center, 96)
        if _logo is None:
            _lp = "assets/logo.png" if os.path.exists("assets/logo.png") else "assets/logo.jpg"
            _logo = Image.open(_lp).convert("RGBA").resize((96, 96), Image.LANCZOS)
    except Exception:
        _logo = None
    if _logo is not None:
        # Flatten onto white so transparent logo pixels don't render black
        _flat = Image.new("RGBA", (96, 96), (255, 255, 255, 255))
        _flat.alpha_composite(_logo)
        _mask = Image.new("L", (96, 96), 0)
        ImageDraw.Draw(_mask).ellipse((0, 0, 96, 96), fill=255)
        img.paste(_flat, (W // 2 - 48, HDR_MID - 48), _mask)
    else:
        d.ellipse([(W // 2 - 48, HDR_MID - 48), (W // 2 + 48, HDR_MID + 48)],
                  outline=c_grid, width=3)

    _mno = tourn_name[:28]
    d.text((W - 12 - get_tw(_mno, f_micro), 9), _mno, fill=c_grey, font=f_micro)
    _round = str(data.get("round_label") or "").upper()
    if _round:
        d.text((12, 9), _round, fill=c_grey, font=f_micro)

    # Team-coloured accent strip framing the header bottom.
    _hgrad(0,    HDR_H - 4, HALF, HDR_H, tc1, _lighten(tc1, 0.45))
    _hgrad(HALF, HDR_H - 4, W,    HDR_H, _lighten(tc2, 0.45), tc2)

    # 2. Context bar (compact): "MATCH N • STADIUM • FMT (N OVERS)"
    BAR_Y1, BAR_Y2 = HDR_H, HDR_H + 32
    _vgrad(0, BAR_Y1, W, BAR_Y2, (238, 240, 243), (227, 230, 235))
    _fmt = "T20" if format_overs <= 20 else "ODI"
    _stadium = str(data.get("stadium") or "").strip()
    _left = f"MATCH {match_id}"
    if _stadium:
        _left += f"   •   {_stadium.upper()}"
    bar_txt = f"{_left}   •   {_fmt} ({format_overs} OVERS)"
    d.text(((W - get_tw(bar_txt, f_bar)) // 2, BAR_Y1 + (BAR_Y2 - BAR_Y1 - _th(f_bar)) // 2),
           bar_txt, fill=c_navy, font=f_bar)

    # 3. Score band: diagonal split of two glossy team-colour gradients
    SB_Y1, SB_Y2 = BAR_Y2, BAR_Y2 + 96
    SB_MID = (SB_Y1 + SB_Y2) // 2
    _band_h = SB_Y2 - SB_Y1
    _SEAM = 0   # straight vertical divider between the two teams (no diagonal)
    _lg_img = Image.new("RGB", (W, _band_h))
    _rg_img = Image.new("RGB", (W, _band_h))
    _lgd, _rgd = ImageDraw.Draw(_lg_img), ImageDraw.Draw(_rg_img)
    _lt, _lb = _lighten(tc1, 0.30), _darken(tc1, 0.80)
    _rt, _rb = _lighten(tc2, 0.30), _darken(tc2, 0.80)
    for _i in range(_band_h):
        _t = _i / _band_h
        _lgd.line([(0, _i), (W, _i)], fill=_lerp(_lt, _lb, _t))
        _rgd.line([(0, _i), (W, _i)], fill=_lerp(_rt, _rb, _t))
    _bmask = Image.new("L", (W, _band_h), 0)
    ImageDraw.Draw(_bmask).polygon(
        [(0, 0), (HALF + _SEAM, 0), (HALF - _SEAM, _band_h), (0, _band_h)], fill=255)
    img.paste(Image.composite(_lg_img, _rg_img, _bmask), (0, SB_Y1))
    d.line([(HALF + _SEAM, SB_Y1), (HALF - _SEAM, SB_Y2)], fill=c_gold_rgb, width=3)

    def _ov_str(td):
        b = td.get("balls", 0)
        if td.get("yet_to_bat") or b == 0: return f"{format_overs}.0"
        return f"{b // 6}.{b % 6}"

    def _draw_bat_icon(cx, cy, col):
        d.ellipse([(cx - 30, cy - 30), (cx + 30, cy + 30)], fill=c_white)
        d.line([(cx - 13, cy + 15), (cx + 4, cy - 3)], fill=col, width=9)
        d.line([(cx + 4, cy - 3), (cx + 12, cy - 11)], fill=col, width=3)
        d.ellipse([(cx + 10, cy - 14), (cx + 16, cy - 8)], fill=col)

    def _draw_ball_icon(cx, cy, col):
        d.ellipse([(cx - 30, cy - 30), (cx + 30, cy + 30)], fill=c_white)
        d.ellipse([(cx - 16, cy - 16), (cx + 16, cy + 16)], fill=col)
        d.line([(cx - 11, cy - 7), (cx + 11, cy + 9)], fill=c_white, width=2)
        d.line([(cx - 8, cy - 11), (cx + 9, cy + 2)], fill=c_white, width=1)

    _draw_bat_icon(38, SB_MID, tc1)
    _draw_ball_icon(W - 38, SB_MID, tc2)

    def _draw_score(td, half_x0, icon_side, chip_x, band_rgb):
        if td.get("yet_to_bat"):
            s = "YET TO BAT"
            d.text((half_x0 + (HALF - get_tw(s, f_score)) // 2, SB_MID - _th(f_score) // 2),
                   s, fill=c_white, font=f_score)
            return
        s = f"{td['runs']}-{td['wickets']}"
        # Score sits toward the outer edge, overs chip toward centre.
        s_cx = half_x0 + (285 if icon_side == "left" else HALF - 285)
        d.text((s_cx - get_tw(s, f_score) // 2, SB_MID - _th(f_score) // 2), s, fill=c_white, font=f_score)
        ov = f"{_ov_str(td)} OVERS"
        cw = get_tw(ov, f_ovr) + 24
        cy1, cy2 = SB_MID - 17, SB_MID + 17
        cx1 = chip_x if icon_side == "left" else chip_x - cw
        d.rounded_rectangle([(cx1, cy1), (cx1 + cw, cy2)], radius=8, fill=_darken(band_rgb))
        d.text((cx1 + 12, SB_MID - _th(f_ovr) // 2 - 1), ov, fill=c_white, font=f_ovr)

    _draw_score(t1_data, 0,    "left",  HALF - 150, tc1)
    _draw_score(t2_data, HALF, "right", HALF + 150, tc2)

    # 4 & 5. Stat grids (batters then bowlers)
    GRID_ROWS = 4
    ROW_H = 50
    GHDR_H = 34

    def _grid_col(offset_x):
        # returns (name_x, mid_col_x, right_col_x) for a half starting at offset_x
        return offset_x + 40, offset_x + HALF - 150, offset_x + HALF - 55

    def _ip_badge(bx, mid, col):
        bw = get_tw("IP", f_col) + 8
        bh = _th(f_col) + 6
        by = mid - bh // 2
        d.rounded_rectangle([(bx, by), (bx + bw, by + bh)], radius=3, fill=col)
        d.text((bx + 4, by + 3), "IP", fill=c_white, font=f_col)
        return bw + 6

    def _draw_grid(y_top, kind, col1_hdr, col2_hdr):
        # Batting strips use the batting team's colour. Bowling strips use the
        # BOWLING team's colour - and team 1's column lists team 2's bowlers
        # (they bowled to team 1), so the bowling-bar colours swap sides.
        left_col  = tc1 if kind == "bat" else tc2
        right_col = tc2 if kind == "bat" else tc1
        # Gradient strips: base colour at the outer edge -> darker toward the seam.
        _hgrad(0,    y_top, HALF, y_top + GHDR_H, left_col, _darken(left_col, 0.72))
        _hgrad(HALF, y_top, W,    y_top + GHDR_H, _darken(right_col, 0.72), right_col)
        hy = y_top + (GHDR_H - _th(f_col)) // 2
        for offset_x in (0, HALF):
            nx, c1, c2 = _grid_col(offset_x)
            d.text((nx, hy), "BATTER" if kind == "bat" else "BOWLER", fill=c_white, font=f_col)
            d.text((c1 - get_tw(col1_hdr, f_col) // 2, hy), col1_hdr, fill=c_white, font=f_col)
            d.text((c2 - get_tw(col2_hdr, f_col) // 2, hy), col2_hdr, fill=c_white, font=f_col)

        body_top = y_top + GHDR_H
        for i in range(GRID_ROWS):
            ry = body_top + i * ROW_H
            if i % 2 == 1:
                d.rectangle([(0, ry), (W, ry + ROW_H)], fill=c_alt)
            d.line([(0, ry + ROW_H), (W, ry + ROW_H)], fill=c_grid, width=1)
        d.line([(HALF, body_top), (HALF, body_top + GRID_ROWS * ROW_H)], fill=c_grid, width=2)

        def _rows(td, offset_x, col):
            nx, c1, c2 = _grid_col(offset_x)
            rows = td["batters"][:4] if kind == "bat" else td["bowlers"][:4]
            ip_name = (td.get("impact_sub") or "").upper()
            for i, r in enumerate(rows):
                mid = body_top + i * ROW_H + ROW_H // 2
                nm = r["name"][:22].upper()
                d.text((nx, mid - _th(f_player) // 2), nm, fill=c_navy, font=f_player)
                mx = nx + get_tw(nm, f_player) + 8
                if ip_name and r["name"].upper() == ip_name:
                    mx += _ip_badge(mx, mid, col)
                if potm and r["name"].upper() == potm.upper():
                    _star(mx + 9, mid, 9)
                if kind == "bat":
                    v1 = f"{r['runs']}{'*' if r.get('not_out') else ''}"
                    v2 = str(r["balls"])
                else:
                    v1 = f"{r['wickets']}-{r['runs']}"
                    v2 = r["overs"]
                d.text((c1 - get_tw(v1, f_runs) // 2, mid - _th(f_runs) // 2), v1, fill=c_navy, font=f_runs)
                d.text((c2 - get_tw(v2, f_balls) // 2, mid - _th(f_balls) // 2), v2, fill=c_grey, font=f_balls)

        _rows(t1_data, 0, left_col)
        _rows(t2_data, HALF, right_col)
        return body_top + GRID_ROWS * ROW_H

    bat_bottom = _draw_grid(SB_Y2, "bat", "R", "B")
    bwl_bottom = _draw_grid(bat_bottom, "bowl", "W-R", "O")

    # 6. Footer (result + POTM): team-tinted navy gradient
    _dt1, _dt2 = _darken(tc1, 0.42), _darken(tc2, 0.42)
    for x in range(W):
        t = x / (W - 1)
        col = _lerp(_dt1, c_navy_rgb, t * 2) if t < 0.5 else _lerp(c_navy_rgb, _dt2, (t - 0.5) * 2)
        d.line([(x, bwl_bottom), (x, H)], fill=col)
    fy = bwl_bottom + (H - bwl_bottom - _th(f_foot)) // 2
    if potm:
        sep = "   |   "
        potm_txt = f"POTM: {potm.upper()}"
        total = get_tw(result_str, f_foot) + get_tw(sep, f_foot) + get_tw(potm_txt, f_foot)
        cx = (W - total) // 2
        d.text((cx, fy), result_str, fill=c_white, font=f_foot)
        cx += get_tw(result_str, f_foot)
        d.text((cx, fy), sep, fill=c_grey, font=f_foot)
        cx += get_tw(sep, f_foot)
        d.text((cx, fy), potm_txt, fill=c_gold, font=f_foot)
    else:
        d.text(((W - get_tw(result_str, f_foot)) // 2, fy), result_str, fill=c_white, font=f_foot)

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    buf.seek(0)
    return buf
