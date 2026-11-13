"""T20 World Cup, ACL and ICA summary cards."""
import io
from PIL import Image, ImageDraw, ImageFont, ImageStat
from cricverse.render.emoji import _fetch_emoji_img



def generate_t20wc_scorecard(data: dict) -> io.BytesIO:
    """Generate an ICC T20 WC themed match summary image using t20_scoreboard.png template."""
    t1 = data["t1"]
    t2 = data["t2"]
    result_str  = data.get("result_str", "")
    potm        = data.get("potm", "")
    match_id    = str(data.get("match_id", "?"))
    round_label = data.get("round_label", "")
    fmt_overs   = data.get("format_overs", 20)

    # Background
    try:
        bg = Image.open("assets/t20_scoreboard.png").convert("RGBA")
    except FileNotFoundError:
        bg = Image.new("RGBA", (975, 634), (15, 15, 40, 255))
    W, H = bg.size
    img = bg.copy()
    d   = ImageDraw.Draw(img)

    # Fonts
    _fbd = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
    _frg = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
    try:
        fTeam   = ImageFont.truetype(_fbd, int(H * 0.048))
        fScore  = ImageFont.truetype(_fbd, int(H * 0.058))
        fOvers  = ImageFont.truetype(_frg, int(H * 0.020))
        fName   = ImageFont.truetype(_fbd, int(H * 0.026))
        fRuns   = ImageFont.truetype(_fbd, int(H * 0.030))
        fBalls  = ImageFont.truetype(_frg, int(H * 0.020))
        fMatch  = ImageFont.truetype(_fbd, int(H * 0.022))
        fResult = ImageFont.truetype(_fbd, int(H * 0.028))
        fPotm   = ImageFont.truetype(_fbd, int(H * 0.020))
    except Exception:
        fTeam = fScore = fOvers = fName = fRuns = fBalls = fMatch = fResult = fPotm = ImageFont.load_default()

    def _tw(t, f):
        return f.getbbox(t)[2] if hasattr(f, "getbbox") else len(t) * 9
    def _th(f):
        bb = f.getbbox("Ag") if hasattr(f, "getbbox") else None
        return (bb[3] - bb[1]) if bb else 12

    # Band height: content-fitted (team name + overs + small padding)
    _band_pad = int(H * 0.030)            # padding around text block
    band_h    = _th(fTeam) + 4 + _th(fOvers) + _band_pad

    T1B_Y1 = int(H * 0.138)               # 144
    T1B_Y2 = T1B_Y1 + band_h
    T1S_Y2 = int(H * 0.508)               # 530
    T2B_Y1 = T1S_Y2
    T2B_Y2 = T2B_Y1 + band_h
    T2S_Y2 = int(H * 0.841)               # 878
    RES_Y1 = T2S_Y2
    RES_Y2 = int(H * 0.901)               # 940 - covers template transition pixels at y=939-940

    COL_MID   = W // 2

    BAT_NAME_X = 18
    BAT_R_X    = int(W * 0.412)
    BAT_B_X    = int(W * 0.463)
    BWL_NAME_X = COL_MID + 20
    BWL_WR_X   = int(W * 0.874)
    BWL_OVR_X  = int(W * 0.948)

    WHITE = (255, 255, 255, 255)
    LGRAY = (170, 170, 170, 255)
    DGRAY = (100, 100, 100, 255)
    DKBLK = (28,  28,  28,  255)
    GOLD  = (255, 210,   0, 255)

    # Helpers
    def _overs(balls):
        if not balls: return str(fmt_overs)
        return str(balls // 6) if balls % 6 == 0 else f"{balls // 6}.{balls % 6}"

    def _score(td):
        w = td.get("wickets", 0)
        return str(td["runs"]) if w >= 10 else f"{td['runs']}-{w}"

    def _paste_logo(emoji_str, bx, by, size):
        """Fetch and paste emoji; return x after the logo (or bx if nothing pasted)."""
        logo = _fetch_emoji_img(emoji_str, size) if emoji_str else None
        if logo:
            img.paste(logo, (bx, by), logo)
            return bx + size + 12
        return bx

    # Match number - above template's green "MATCH SUMMARY" (y=64-98)
    ctx_line = f"MATCH {match_id}"
    if round_label:
        ctx_line += f"  •  {round_label.upper()}"
    d.text(((W - _tw(ctx_line, fMatch)) // 2, int(H * 0.022)),
           ctx_line, fill=(200, 200, 200, 255), font=fMatch)

    # Team band
    def _hex_rgba(h, alpha=255):
        h = (h or "#6B7280").lstrip("#")
        try:
            return tuple(int(h[i:i+2], 16) for i in (0, 2, 4)) + (alpha,)
        except Exception:
            return (107, 114, 128, alpha)

    BALL_COLOR = (140, 20, 30, 255)

    def draw_band(td, y1, y2):
        d.rectangle([(0, y1), (W, y2)], fill=_hex_rgba(td.get("color", "#6B7280")))
        band_h  = y2 - y1
        logo_sz = int(band_h * 0.80)
        logo_y  = y1 + (band_h - logo_sz) // 2
        name_x  = _paste_logo(td.get("logo_emoji"), 16, logo_y, logo_sz)
        sep_x   = 16 + logo_sz + 8
        if name_x == 16:
            d.line([(sep_x, y1 + 4), (sep_x, y2 - 4)], fill=(255, 255, 255, 230), width=5)
            name_x = sep_x + 22
        name_h  = _th(fTeam) + 4 + _th(fOvers)
        block_y = y1 + (band_h - name_h) // 2
        d.text((name_x, block_y), td["name"][:18], fill=WHITE, font=fTeam)
        ovr_y   = block_y + _th(fTeam) + 4
        ovr_val = _overs(td.get('balls', 0))
        d.text((name_x,                          ovr_y), "OVERS ",  fill=(150, 150, 150, 255), font=fOvers)
        d.text((name_x + _tw("OVERS ", fOvers),  ovr_y), ovr_val,   fill=WHITE,                font=fOvers)
        sc   = _score(td)
        sc_x = W - _tw(sc, fScore) - 24
        sc_y = y1 + (band_h - _th(fScore)) // 2
        d.text((sc_x, sc_y), sc, fill=WHITE, font=fScore)

    # Stats table (no header row - matches ICC reference style)
    def draw_stats(td, y1, y2):
        d.rectangle([(0, y1), (W, y2)], fill=(255, 255, 255, 255))
        row_h = (y2 - y1) // 4
        # Pass 1: row backgrounds + horizontal dividers
        for i in range(4):
            ry = y1 + i * row_h
            if i % 2 == 1:
                d.rectangle([(0, ry), (W, ry + row_h)], fill=(246, 246, 246, 255))
            d.line([(0, ry + row_h), (W, ry + row_h)], fill=(220, 220, 220, 255), width=1)
        # Column separator drawn AFTER row backgrounds so it shows in all rows
        d.line([(COL_MID, y1), (COL_MID, y2)], fill=(200, 200, 200, 255), width=2)
        # Pass 2: text
        for i in range(4):
            ry  = y1 + i * row_h
            mid = ry + row_h // 2
            ny  = mid - _th(fName)  // 2
            ry2 = mid - _th(fRuns)  // 2
            by2 = mid - _th(fBalls) // 2
            if i < len(td.get("batters", [])):
                b  = td["batters"][i]
                nm = b["name"][:18].upper()
                d.text((BAT_NAME_X, ny), nm, fill=DKBLK, font=fName)
                if potm and b["name"].upper() == potm.upper():
                    d.text((BAT_NAME_X + _tw(nm, fName) + 5, ny), "★", fill=GOLD, font=fName)
                rs = f"{b['runs']}{'*' if b.get('not_out') else ''}"
                d.text((BAT_R_X - _tw(rs,              fRuns )//2, ry2), rs,              fill=DKBLK, font=fRuns)
                d.text((BAT_B_X - _tw(str(b["balls"]), fBalls)//2, by2), str(b["balls"]), fill=DGRAY, font=fBalls)
            if i < len(td.get("bowlers", [])):
                bw = td["bowlers"][i]
                nm = bw["name"][:18].upper()
                d.text((BWL_NAME_X, ny), nm, fill=DKBLK, font=fName)
                if potm and bw["name"].upper() == potm.upper():
                    d.text((BWL_NAME_X + _tw(nm, fName) + 5, ny), "★", fill=GOLD, font=fName)
                wr = f"{bw['wickets']}-{bw['runs']}"
                d.text((BWL_WR_X  - _tw(wr,           fRuns )//2, ry2), wr,           fill=DKBLK, font=fRuns)
                d.text((BWL_OVR_X - _tw(bw["overs"],  fBalls)//2, by2), bw["overs"],  fill=DGRAY, font=fBalls)

    # Render both teams
    draw_band(t1,  T1B_Y1, T1B_Y2)
    draw_stats(t1, T1B_Y2, T1S_Y2)
    draw_band(t2,  T2B_Y1, T2B_Y2)
    draw_stats(t2, T2B_Y2, T2S_Y2)

    # Result area layout
    SPON_DARK = (0, 4, 29, 255)           # matches template sponsor bar colour
    RES_PAD_X = int(W * 0.009)
    RES_PAD_Y = int((RES_Y2 - RES_Y1) * 0.05)
    RES_R     = int(W * 0.011)
    bar_y1    = RES_Y1 + RES_PAD_Y
    bar_y2    = RES_Y2 - RES_PAD_Y
    bar_mid   = (bar_y1 + bar_y2) // 2
    # 1. Cover template: white top half, dark bottom half
    d.rectangle([(0, RES_Y1), (W, bar_mid)], fill=(255, 255, 255, 255))
    d.rectangle([(0, bar_mid), (W, RES_Y2)], fill=SPON_DARK)
    # 2. White rounded bottom corners visible against the dark below
    WH_R = min(int(W * 0.012), (bar_mid - RES_Y1) // 2 - 1)
    d.rounded_rectangle([(0, RES_Y1), (W, bar_mid)], radius=WH_R, fill=(255, 255, 255, 255))
    # 3. Blue result bar straddles both halves
    d.rounded_rectangle([(RES_PAD_X, bar_y1), (W - RES_PAD_X, bar_y2)], radius=RES_R, fill=(0, 30, 138, 255))
    res_cy = (bar_y1 + bar_y2) // 2
    if potm:
        total_h = _th(fResult) + 3 + _th(fPotm)
        res_y   = res_cy - total_h // 2
        d.text(((W - _tw(result_str, fResult)) // 2, res_y), result_str, fill=WHITE, font=fResult)
        potm_txt = f"PLAYER OF THE MATCH: {potm.upper()}"
        d.text(((W - _tw(potm_txt, fPotm)) // 2, res_y + _th(fResult) + 3), potm_txt, fill=GOLD, font=fPotm)
    else:
        d.text(((W - _tw(result_str, fResult)) // 2, res_cy - _th(fResult) // 2),
               result_str, fill=WHITE, font=fResult)

    # Flatten RGBA -> RGB
    final = Image.new("RGB", img.size, (255, 255, 255))
    final.paste(img, mask=img.split()[3])
    buf = io.BytesIO()
    final.save(buf, format="PNG")
    buf.seek(0)
    return buf


def _tpl_font(size):
    """Bold TrueType at `size`, shared by every scorecard template renderer."""
    for p in ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",      # Linux deploy host
              "/System/Library/Fonts/Supplemental/Arial Bold.ttf",         # macOS
              "C:/Windows/Fonts/arialbd.ttf",                              # Windows
              "assets/fonts/DejaVuSans-Bold.ttf"):                         # bundled fallback
        try:
            return ImageFont.truetype(p, size)
        except Exception:
            continue
    return ImageFont.load_default()


_acl_font = _tpl_font   # the ACL renderer's original name


def generate_acl_match_summary(data: dict) -> io.BytesIO:
    """Render the ACL 'MATCH SUMMARY' card by filling assets/acl_scoreboard.png with live
    match data: per-team logo (from the tournament logo command) + colour, score in the dark
    cap, batter runs/balls in the colour block, bowler figures in the BOWLING team's colour,
    and the result on the trophy bar. Text colour auto-contrasts against the template."""
    DARK, WHITE = (12, 28, 68), (255, 255, 255)
    img = Image.open("assets/acl_scoreboard.png").convert("RGBA")
    # Flatten the baked green "best bowler" strip AND its diagonal notch in both bowler
    # panels -> clean uniform white box. Restricted to the safe interior so the panel's
    # outer rounded border is preserved.
    _ip = img.load()
    for (x0, x1, y0, y1) in ((948, 1543, 362, 503), (948, 1543, 605, 747)):
        for yy in range(y0, y1):
            for xx in range(x0, x1):
                r, g, b, a = _ip[xx, yy]
                is_green = g > r + 8 and g > b + 5 and g > 70
                is_line  = abs(r - g) < 20 and abs(g - b) < 20 and 150 < r < 249
                if is_green or is_line:
                    _ip[xx, yy] = (252, 252, 252, 255)

    # Recolor each team-row's coloured frame (header bar + logo cap + score cap +
    # run/over block) to that team's colour - swap only Hue/Saturation in HSV. The
    # template bakes the top row's frame lighter than the bottom, so each frame's
    # brightness is shifted to a common (lighter) mean V -> both rows read the same,
    # with the within-frame gradient kept intact. White panels / grey grid (low
    # saturation) are untouched by the mask.
    from colorsys import rgb_to_hsv as _r2h
    FRAME_V_TARGET = 185
    def _rc_hex(c):
        try:
            c = (c or "").lstrip("#"); return tuple(int(c[i:i+2], 16) for i in (0, 2, 4))
        except Exception:
            return (107, 114, 128)
    def _recolor(box, rgb):
        th, ts, _tv = _r2h(rgb[0]/255, rgb[1]/255, rgb[2]/255)
        H = int(th*255); S = int(ts*255)
        reg = img.crop(box).convert("RGB")
        h, s, v = reg.convert("HSV").split()
        mask = s.point(lambda x: 255 if x > 70 else 0)
        _shift = FRAME_V_TARGET - ImageStat.Stat(v, mask).mean[0]
        v.paste(v.point(lambda x: max(0, min(255, int(x + _shift)))), (0, 0), mask)
        h.paste(Image.new("L", reg.size, H), (0, 0), mask)
        s.paste(Image.new("L", reg.size, S), (0, 0), mask)
        img.paste(Image.merge("HSV", (h, s, v)).convert("RGB"), (box[0], box[1]))
    try:
        _recolor((88, 278, 1556, 515), _rc_hex((data.get("t1") or {}).get("color")))
        _recolor((88, 525, 1556, 760), _rc_hex((data.get("t2") or {}).get("color")))
    except Exception as _rc_err:
        print(f"ACL team-colour recolor skipped: {_rc_err}")

    d = ImageDraw.Draw(img)
    # Redraw a 3-row grid in the bowling box identical to the batting section.
    for gy in (406, 452, 650, 696):
        d.line([(952, gy), (1543, gy)], fill=(229, 229, 233), width=2)
    px = img.convert("RGB").load()

    f_name, f_score, f_overs, f_toss = _acl_font(50), _acl_font(56), _acl_font(27), _acl_font(24)
    f_bname, f_runs, f_balls = _acl_font(31), _acl_font(37), _acl_font(25)
    f_title, f_troph = _acl_font(32), _acl_font(52)

    def tw(t, f): return d.textbbox((0, 0), t, font=f)[2]
    def th(f):    bb = d.textbbox((0, 0), "Ag", f); return bb[3] - bb[1], bb[1]
    def fit(s, max_w, base):
        sz = base; f = _acl_font(sz)
        while tw(s, f) > max_w and sz > 17:
            sz -= 1; f = _acl_font(sz)
        return f
    def _dark_bg(x, y):
        try:
            r, g, b = px[max(0, min(img.width-1, int(x))), max(0, min(img.height-1, int(y)))]
            return (0.299*r + 0.587*g + 0.114*b) < 140
        except Exception:
            return True
    def text(x, y, s, f, anchor="lm", color=None):
        s = str(s); w = tw(s, f); h, off = th(f)
        dx = x - w/2 if anchor[0] == "m" else (x - w if anchor[0] == "r" else x)
        d.text((dx, y - h/2 - off), s, fill=(color or (WHITE if _dark_bg(x, y) else DARK)), font=f)
    def _hex(c):
        try:
            c = (c or "").lstrip("#"); return tuple(int(c[i:i+2], 16) for i in (0, 2, 4))
        except Exception:
            return (107, 114, 128)
    def paste_logo(emoji, cx, cy, size, fb):
        logo = _fetch_emoji_img(emoji, size) if emoji else None
        if logo is None:
            logo = Image.new("RGBA", (size, size), (0, 0, 0, 0))
            ImageDraw.Draw(logo).ellipse([2, 2, size-2, size-2], fill=fb)
        img.paste(logo, (int(cx - size/2), int(cy - size/2)), logo)
    def _overs(b): return str(b // 6) if b % 6 == 0 else f"{b//6}.{b%6}"
    def _score(t):
        if t.get("yet_to_bat"): return "—"
        w = t.get("wickets", 0)
        return str(t.get("runs", 0)) if w >= 10 else f"{t.get('runs', 0)}-{w}"

    # Title strip: "MATCH <id> • <Stadium>" (falls back to round/tournament label if no venue/id).
    _mid = str(data.get("match_id") or "").strip()
    _venue = (data.get("stadium") or "").strip()
    if _mid and _mid != "?" and _venue:
        rl = f"MATCH {_mid} • {_venue}".upper()
    elif _mid and _mid != "?":
        rl = f"MATCH {_mid}".upper()
    else:
        rl = (data.get("round_label") or data.get("tourn_name") or "").upper()
    if rl:
        text(865, 200, rl[:60], fit(rl[:60], 900, 32), "mm")

    rows = {
        "t1": dict(hy=320, logo_cy=415, scap=(1414, 320), rows_y=[383, 432, 481], other="t2"),
        "t2": dict(hy=568, logo_cy=663, scap=(1412, 566), rows_y=[627, 676, 725], other="t1"),
    }
    NAME_X, OVERS_R = 272, 1258
    BAT_NAME_X, RUNS_X, BALLS_R = 270, 722, 898
    # Bowling mirrors batting: NAME (wide) | PERFORMANCE (big, = runs) | OVERS (small, = balls).
    BOWL_NAME_X, BOWL_PERF_X, BOWL_OV_R = 967, 1372, 1528

    def ip_badge(x, y, fsize=20):
        """Small orange 'IP' badge marking an impact-sub player; returns the width drawn."""
        f = _acl_font(fsize)
        hh = th(f)[0]
        bw_px = tw("IP", f) + 12
        bh_px = hh + 10
        d.rounded_rectangle([(x, y - bh_px / 2), (x + bw_px, y + bh_px / 2)], radius=4, fill=(196, 75, 26))
        text(x + 6, y, "IP", f, "lm", WHITE)
        return bw_px + 8

    LOGO_DY = -12   # nudge both team logos higher in their caps
    for key in ("t1", "t2"):
        t = data.get(key) or {}; cfg = rows[key]
        col = _hex(t.get("color")); bowl_col = _hex((data.get(cfg["other"]) or {}).get("color"))
        paste_logo(t.get("logo_emoji"), 172, cfg["logo_cy"] + LOGO_DY, 120, col)

        nm = (t.get("name") or "")[:30]
        _toss_on = data.get("toss_team") and data["toss_team"] == t.get("name")
        # Fit the name into the space before the overs label (reserve a TOSS chip when shown)
        _nm_max_w = (OVERS_R - 156) - NAME_X - 24 - (88 if _toss_on else 0)
        f_nm = fit(nm, _nm_max_w, 50)
        text(NAME_X, cfg["hy"], nm, f_nm, "lm", WHITE)
        if _toss_on:
            text(NAME_X + tw(nm, f_nm) + 22, cfg["hy"], "TOSS", f_toss, "lm", WHITE)
        text(OVERS_R, cfg["hy"], f"{_overs(t.get('balls', 0))} OVERS", f_overs, "rm", WHITE)
        text(cfg["scap"][0], cfg["scap"][1], _score(t), f_score, "mm", WHITE)

        # Names take the team's colour (white fallback only where they sit on a dark strip).
        def name_col(x, y, base): return WHITE if _dark_bg(x, y) else base
        ip_name = (t.get("impact_sub") or "").upper()
        for i, b in enumerate((t.get("batters") or [])[:3]):
            y = cfg["rows_y"][i]; star = "*" if b.get("not_out") else ""
            nm = b["name"].upper()
            bf = fit(nm, 400, 31)
            text(BAT_NAME_X, y, nm, bf, "lm", name_col(BAT_NAME_X, y, col))
            if ip_name and nm == ip_name:
                ip_badge(BAT_NAME_X + tw(nm, bf) + 10, y)
            text(RUNS_X, y, f"{b['runs']}{star}", f_runs, "lm", WHITE)
            text(BALLS_R, y, str(b["balls"]), f_balls, "rm", WHITE)

        for i, bw in enumerate((t.get("bowlers") or [])[:3]):
            y = cfg["rows_y"][i]; nm = bw["name"].upper()
            wf = fit(nm, 380, 31)
            text(BOWL_NAME_X, y, nm, wf, "lm", name_col(BOWL_NAME_X, y, bowl_col))
            if ip_name and nm == ip_name:
                ip_badge(BOWL_NAME_X + tw(nm, wf) + 10, y)
            figcol = WHITE if _dark_bg(BOWL_PERF_X + 30, y) else bowl_col
            text(BOWL_PERF_X, y, f"{bw['wickets']}-{bw['runs']}", f_runs, "lm", figcol)
            text(BOWL_OV_R, y, str(bw.get("overs", "")).split(".")[0], f_balls, "rm")

    res = (data.get("result_str") or "").upper()
    potm = data.get("potm")
    if potm:
        text(910, 810, res[:46], _acl_font(42), "mm", WHITE)
        text(910, 849, f"PLAYER OF THE MATCH  —  {str(potm).upper()}", _acl_font(23), "mm", WHITE)
    else:
        text(910, 828, res[:46], f_troph, "mm", WHITE)

    out = Image.new("RGB", img.size, (255, 255, 255))
    out.paste(img, mask=img.split()[3])
    buf = io.BytesIO(); out.save(buf, format="PNG"); buf.seek(0)
    return buf


def generate_ica_match_summary(data: dict) -> io.BytesIO:
    """Render the ICA 'MATCH SUMMARY' card by filling assets/ICA_scorecard.png with live
    match data. Coordinates pixel-scanned from the template (1508×1043):
      • two team bands (y 256-395 / 578-722): logo cap x51-179, name + overs on the navy,
        score in the gold wedge (its left edge slopes, so the score sits at x≈1338)
      • two white panels (y 396-576 / 722-906) split by the baked divider at x≈962:
        top-3 batters on the left, top-3 bowlers on the right
      • MATCH No box: x1161-1463, label ends at x1310, so the id goes at x≈1388
    The template has no result strip, so the canvas is extended by RESULT_BAND px and the
    result + POTM bar is drawn there - none of the artwork is painted over."""
    NAVY, WHITE, GOLD = (10, 22, 60), (255, 255, 255), (245, 199, 74)
    BG, LINE = (0, 7, 25), (224, 226, 234)
    RESULT_BAND = 112

    tpl = Image.open("assets/ICA_scorecard.png").convert("RGBA")
    W, H = tpl.size
    img = Image.new("RGBA", (W, H + RESULT_BAND), BG + (255,))
    img.paste(tpl, (0, 0), tpl)
    d = ImageDraw.Draw(img)

    f_name, f_overs, f_score = _tpl_font(46), _tpl_font(26), _tpl_font(54)
    f_bname, f_runs, f_balls = _tpl_font(28), _tpl_font(30), _tpl_font(22)

    def tw(t, f): return d.textbbox((0, 0), str(t), font=f)[2]
    def th(f):    bb = d.textbbox((0, 0), "Ag", f); return bb[3] - bb[1], bb[1]
    def fit(s, max_w, base, floor=17):
        sz = base; f = _tpl_font(sz)
        while tw(s, f) > max_w and sz > floor:
            sz -= 1; f = _tpl_font(sz)
        return f
    def text(x, y, s, f, anchor="lm", color=WHITE):
        s = str(s); w = tw(s, f); h, off = th(f)
        dx = x - w / 2 if anchor[0] == "m" else (x - w if anchor[0] == "r" else x)
        d.text((dx, y - h / 2 - off), s, fill=color, font=f)
    def _hex(c):
        try:
            c = (c or "").lstrip("#"); return tuple(int(c[i:i+2], 16) for i in (0, 2, 4))
        except Exception:
            return (107, 114, 128)
    def _readable(rgb):
        """Team colours are picked for Discord embeds, so some are too pale to read on
        white - darken anything above the luminance the panel can carry."""
        lum = 0.299 * rgb[0] + 0.587 * rgb[1] + 0.114 * rgb[2]
        if lum <= 135:
            return rgb
        k = 135 / max(lum, 1)
        return tuple(int(c * k) for c in rgb)
    def paste_logo(emoji, cx, cy, size, fb):
        logo = _fetch_emoji_img(emoji, size) if emoji else None
        if logo is None:
            logo = Image.new("RGBA", (size, size), (0, 0, 0, 0))
            ImageDraw.Draw(logo).ellipse([2, 2, size - 2, size - 2], fill=fb)
        img.paste(logo, (int(cx - size / 2), int(cy - size / 2)), logo)
    def _overs(b): return str(b // 6) if b % 6 == 0 else f"{b//6}.{b%6}"
    def _score(t):
        if t.get("yet_to_bat"): return "—"
        w = t.get("wickets", 0)
        return str(t.get("runs", 0)) if w >= 10 else f"{t.get('runs', 0)}-{w}"
    def ip_badge(x, y, fsize=18):
        """Small orange 'IP' badge marking an impact-sub player; returns the width drawn."""
        f = _tpl_font(fsize)
        bw_px, bh_px = tw("IP", f) + 12, th(f)[0] + 10
        d.rounded_rectangle([(x, y - bh_px / 2), (x + bw_px, y + bh_px / 2)], radius=4, fill=(196, 75, 26))
        text(x + 6, y, "IP", f, "lm", WHITE)
        return bw_px + 8

    # Match number into the template's "MATCH No :" box.
    _mid = str(data.get("match_id") or "").strip()
    if _mid and _mid != "?":
        text(1388, 164, _mid, fit(_mid, 130, 32), "mm", GOLD)

    rows = {
        "t1": dict(band_y=325, logo_cy=324, panel=(396, 576), wedge_x=1338, other="t2"),
        "t2": dict(band_y=650, logo_cy=646, panel=(722, 906), wedge_x=1338, other="t1"),
    }
    NAME_X, OVERS_R, LOGO_SZ = 200, 1150, 96
    BAT_NAME_X, BAT_RUNS_X, BAT_BALLS_R = 70, 790, 935
    BOWL_NAME_X, BOWL_FIG_X, BOWL_OV_R = 1000, 1285, 1460

    for key in ("t1", "t2"):
        t = data.get(key) or {}
        cfg = rows[key]
        col = _readable(_hex(t.get("color")))
        bowl_col = _readable(_hex((data.get(cfg["other"]) or {}).get("color")))
        paste_logo(t.get("logo_emoji"), 115, cfg["logo_cy"], LOGO_SZ, _hex(t.get("color")))

        nm = (t.get("name") or "")[:30]
        _toss_on = data.get("toss_team") and data["toss_team"] == t.get("name")
        _nm_max_w = (OVERS_R - 170) - NAME_X - (100 if _toss_on else 0)
        f_nm = fit(nm, _nm_max_w, 46)
        text(NAME_X, cfg["band_y"], nm, f_nm, "lm", WHITE)
        if _toss_on:
            text(NAME_X + tw(nm, f_nm) + 20, cfg["band_y"], "TOSS", _tpl_font(24), "lm", GOLD)
        text(OVERS_R, cfg["band_y"], f"{_overs(t.get('balls', 0))} OVERS", f_overs, "rm", WHITE)
        text(cfg["wedge_x"], cfg["band_y"], _score(t), f_score, "mm", NAVY)

        # Panel: 3 evenly-spaced rows, with the same divider grey as the baked centre line.
        y0, y1 = cfg["panel"]
        rh = (y1 - y0) / 3
        for i in (1, 2):
            gy = y0 + rh * i
            d.line([(60, gy), (935, gy)], fill=LINE, width=2)
            d.line([(990, gy), (1460, gy)], fill=LINE, width=2)
        rows_y = [int(y0 + rh / 2 + rh * i) for i in range(3)]

        ip_name = (t.get("impact_sub") or "").upper()
        for i, b in enumerate((t.get("batters") or [])[:3]):
            y = rows_y[i]
            nm = b["name"].upper()
            bf = fit(nm, BAT_RUNS_X - BAT_NAME_X - 60, 28)
            text(BAT_NAME_X, y, nm, bf, "lm", col)
            if ip_name and nm == ip_name:
                ip_badge(BAT_NAME_X + tw(nm, bf) + 10, y)
            text(BAT_RUNS_X, y, f"{b['runs']}{'*' if b.get('not_out') else ''}", f_runs, "lm", NAVY)
            text(BAT_BALLS_R, y, f"({b['balls']})", f_balls, "rm", (120, 126, 145))

        for i, bw in enumerate((t.get("bowlers") or [])[:3]):
            y = rows_y[i]
            nm = bw["name"].upper()
            wf = fit(nm, BOWL_FIG_X - BOWL_NAME_X - 30, 28)
            text(BOWL_NAME_X, y, nm, wf, "lm", bowl_col)
            if ip_name and nm == ip_name:
                ip_badge(BOWL_NAME_X + tw(nm, wf) + 10, y)
            text(BOWL_FIG_X, y, f"{bw['wickets']}-{bw['runs']}", f_runs, "lm", NAVY)
            text(BOWL_OV_R, y, f"({str(bw.get('overs', '')).split('.')[0]})", f_balls, "rm", (120, 126, 145))

    # Result bar in the added band - the template itself ends at the sponsor strip.
    bar_top, bar_bot = H + 10, H + RESULT_BAND - 10
    d.rounded_rectangle([44, bar_top, W - 44, bar_bot], radius=16,
                        fill=(8, 20, 58), outline=(212, 164, 60), width=3)
    res = (data.get("result_str") or "").upper()
    if res:
        text(W / 2, bar_top + 34, res[:56], fit(res[:56], W - 160, 40, 20), "mm", GOLD)
    sub = " • ".join(x for x in (
        (data.get("round_label") or "").upper(),
        (data.get("stadium") or "").upper(),
        f"POTM — {str(data['potm']).upper()}" if data.get("potm") else "",
    ) if x)
    if sub:
        text(W / 2, bar_top + 72, sub[:80], fit(sub[:80], W - 160, 24, 14), "mm", WHITE)

    out = Image.new("RGB", img.size, BG)
    out.paste(img, mask=img.split()[3])
    buf = io.BytesIO(); out.save(buf, format="PNG"); buf.seek(0)
    return buf
