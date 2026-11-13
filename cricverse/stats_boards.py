"""Global stats boards."""
import discord
from core import global_stats as gstats



# ---- Global stats leaderboards (cv gs) ----

# key -> (label, emoji, qualification note shown in the footer)
# key -> (label, emoji, footer-note, kind). kind routes rendering:
#   "counter" -> player-counter rows (_gs_board_rows)
#   "rating"  -> ICC-style rating rows (gstats.rating_leaderboard, key after "rating_")
#   "team"    -> team-total records (gstats.team_records; key is team_high / team_low)
GS_BOARDS = {
    "runs":        ("Most Runs", "🏏", None, "counter"),
    "wickets":     ("Most Wickets", "🎯", None, "counter"),
    "matches":     ("Most Matches", "🏟️", None, "counter"),
    "sixes":       ("Most Sixes", "💥", None, "counter"),
    "fours":       ("Most Fours", "🏹", None, "counter"),
    "hundreds":    ("Most 100s", "💯", None, "counter"),
    "fifties":     ("Most 50s", "🎖️", None, "counter"),
    "hs":          ("Highest Score", "🚀", None, "counter"),
    "bbf":         ("Best Bowling Figures", "🎳", None, "counter"),
    "bat_avg":     ("Best Batting Average", "📈", "min 30 balls faced + 1 dismissal", "counter"),
    "sr":          ("Best Strike Rate", "⚡", "min 30 balls faced", "counter"),
    "econ":        ("Best Economy", "🪙", "min 5 overs bowled", "counter"),
    "bowl_avg":    ("Best Bowling Average", "📉", "min 3 wickets", "counter"),
    "five_hauls":  ("Most 5-Wicket Hauls", "🖐️", None, "counter"),
    "ducks":       ("Most Ducks", "🦆", None, "counter"),
    "rating_bat":  ("Top Batting Ratings", "🏅", "ICC-style · min 5 innings", "rating"),
    "rating_bowl": ("Top Bowling Ratings", "🎖️", "ICC-style · min 5 innings", "rating"),
    "rating_ar":   ("Top All-Rounder Ratings", "🌟", "ICC-style · bat×bowl", "rating"),
    "team_high":   ("Highest Team Totals", "🔺", None, "team"),
    "team_low":    ("Lowest Team Totals", "🔻", "completed innings only", "team"),
}

def _gs_board_rows(cat_key, fmt=None, top=10):
    """(sort_value, name, display) rows for one counter leaderboard, best first. fmt None
    means all formats combined; otherwise only that format's numbers. Rate boards carry a
    volume hint in the display so a 3-ball cameo is readable next to a career."""
    totals = gstats.format_totals(fmt) if fmt else gstats.combined_totals()
    rows = []
    for name, t in totals.items():
        if cat_key in ("runs", "wickets", "matches", "sixes", "fours", "hundreds", "fifties", "five_hauls", "ducks"):
            if t[cat_key] > 0:
                rows.append((t[cat_key], name, str(t[cat_key])))
        elif cat_key == "hs":
            if t["hs"] > 0:
                # +0.5 so 105* outranks 105 in the sort, matching the HS convention
                rows.append((t["hs"] + (0.5 if t["hs_not_out"] else 0), name,
                             f"{t['hs']}{'*' if t['hs_not_out'] else ''}"))
        elif cat_key == "bbf":
            if t["best_runs"] >= 0:
                # more wickets wins; fewer runs breaks ties (5/20 beats 5/44 beats 4/10)
                rows.append((t["best_wkts"] * 1000 - t["best_runs"], name,
                             f"{t['best_wkts']}/{t['best_runs']}"))
        elif cat_key == "bat_avg":
            if t["balls"] >= 30 and t["outs"] > 0:
                v = t["runs"] / t["outs"]
                rows.append((v, name, f"{v:.1f} ({t['runs']} runs)"))
        elif cat_key == "sr":
            if t["balls"] >= 30:
                v = t["runs"] / t["balls"] * 100
                rows.append((v, name, f"{v:.1f} ({t['balls']} balls)"))
        elif cat_key == "econ":
            if t["balls_bowled"] >= 30:
                v = t["runs_conceded"] / t["balls_bowled"] * 6
                rows.append((-v, name, f"{v:.2f} ({t['balls_bowled'] // 6}.{t['balls_bowled'] % 6} ov)"))
        elif cat_key == "bowl_avg":
            if t["wickets"] >= 3:
                v = t["runs_conceded"] / t["wickets"]
                rows.append((-v, name, f"{v:.1f} ({t['wickets']} wkts)"))
    rows.sort(key=lambda r: r[0], reverse=True)
    return rows[:top]

def build_gs_board_embed(cat_key, fmt=None):
    label, emoji, note, kind = GS_BOARDS[cat_key]
    fmt_label = _GS_FMT_LABELS[fmt].title() if fmt else "All Formats"
    if kind == "team":
        recs = gstats.team_records(fmt, high=(cat_key == "team_high"))
        desc = "\n".join(
            f"`{i + 1:>2}.` **{r['total']}/{r['wickets']}** — {r['team']} vs {r['opponent']}"
            for i, r in enumerate(recs)) or "*No team totals recorded yet.*"
    elif kind == "rating":
        rows = gstats.rating_leaderboard(cat_key.split("_", 1)[1], fmt)
        desc = "\n".join(f"`{i + 1:>2}.` **{n}** — **{v}** ({note2})"
                         for i, (v, n, note2) in enumerate(rows)) or "*Nobody qualifies yet.*"
    else:
        rows = _gs_board_rows(cat_key, fmt)
        desc = "\n".join(f"`{i + 1:>2}.` **{n}** — {disp}" for i, (_, n, disp) in enumerate(rows)) \
            or "*Nobody qualifies for this board yet.*"
    embed = discord.Embed(title=f"🌍 {fmt_label} Leaderboard — {emoji} {label}",
                          description=desc, color=discord.Color.gold())
    foot = f"{gstats.player_count()} players tracked"
    if note:
        foot += f" · {note}"
    embed.set_footer(text=foot + " · cv gs <name> for a player card")
    return embed

_GS_FMT_LABELS = {"t20": "T20", "odi": "ODI", "test": "TEST", "custom": "CUSTOM OVERS"}

def build_gs_player_embed(name, p, fmt):
    """Two-column scorecard-sheet embed for one player in one format."""
    f = p[fmt]
    g = lambda k: f.get(k, 0)

    bat_avg = f"{g('runs') / g('outs'):.2f}" if g("outs") else ("—" if not g("runs") else f"{g('runs')}*")
    bat_sr = f"{g('runs') / g('balls') * 100:.1f}" if g("balls") else "0"
    hs = "—"
    if g("bat_innings"):
        hs = f"{g('hs')}{'*' if f.get('hs_not_out') else ''}"
        if g("hs_balls"):
            hs += f"({g('hs_balls')})"
    bat_rows = [
        ("Inns", g("bat_innings")), ("Runs", g("runs")),
        ("50s", g("fifties")), ("100s", g("hundreds")),
        ("4/6", f"{g('fours')}/{g('sixes')}"), ("Avg", bat_avg),
        ("SR", bat_sr), ("Ducks", g("ducks")), ("HS", hs),
    ]

    bowl_avg = f"{g('runs_conceded') / g('wickets'):.2f}" if g("wickets") else "0"
    bowl_sr = f"{g('balls_bowled') / g('wickets'):.1f}" if g("wickets") else "0"
    econ = f"{g('runs_conceded') / g('balls_bowled') * 6:.1f}" if g("balls_bowled") else "0"
    bbf = f"{g('best_wkts')}/{g('best_runs')}" if f.get("best_runs", -1) >= 0 else "—"
    bowl_rows = [
        ("Inns", g("bowl_innings")), ("Wickets", g("wickets")),
        ("3-Fers", g("three_hauls")), ("5-Fers", g("five_hauls")),
        ("Hattricks", g("hattricks")), ("Avg", bowl_avg),
        ("Economy", econ), ("SR", bowl_sr), ("BBF", bbf),
    ]

    left = ["Batting"] + [f"{k}: {v}" for k, v in bat_rows]
    right = ["Bowling"] + [f"{k}: {v}" for k, v in bowl_rows]
    width = max(len(s) for s in left) + 4
    sheet = "\n".join(f"{l:<{width}}{r}".rstrip() for l, r in zip(left, right))

    # ICC-style ratings line for this format (only shows the disciplines the player has).
    # A rank appears once the player clears the board's min-innings bar.
    r = gstats.player_ratings(name).get(fmt, {})
    def _rk(kind):
        rr = gstats.rating_rank(name, kind, fmt)
        return f" #{rr[0]}/{rr[1]}" if rr else ""
    rating_bits = []
    if r.get("bat_inns"):
        rating_bits.append(f"🏅 Bat **{r['bat']}**{_rk('bat')}")
    if r.get("bowl_inns"):
        rating_bits.append(f"🎖️ Bowl **{r['bowl']}**{_rk('bowl')}")
    if r.get("bat_inns") and r.get("bowl_inns"):
        rating_bits.append(f"🌟 AR **{r['ar']}**{_rk('ar')}")
    rating_line = ("\n" + " · ".join(rating_bits)) if rating_bits else ""

    embed = discord.Embed(
        title=f"🌍 Global Stats — {name}",
        description=f"**{_GS_FMT_LABELS[fmt]}** · {f.get('matches', 0)} matches\n```\n{sheet}\n```{rating_line}",
        color=discord.Color.blurple(),
    )
    embed.set_footer(text="Ratings are ICC-style (0-1000, form-weighted) · matches count only games batted/bowled")
    return embed

class GlobalPlayerCardView(discord.ui.View):
    """Format pager for the player card - one page per format the player has stats in."""
    def __init__(self, name, p, active):
        super().__init__(timeout=600)
        self.name, self.p = name, p
        for fmt in (k for k in gstats.FORMATS if k in p):
            self.add_item(self._fmt_button(fmt, fmt == active))

    def _fmt_button(self, fmt, is_active):
        btn = discord.ui.Button(
            label=_GS_FMT_LABELS[fmt],
            style=discord.ButtonStyle.primary if is_active else discord.ButtonStyle.secondary,
            disabled=is_active,
        )
        async def _flip(interaction: discord.Interaction, _f=fmt):
            await interaction.response.edit_message(
                embed=build_gs_player_embed(self.name, self.p, _f),
                view=GlobalPlayerCardView(self.name, self.p, _f),
            )
        btn.callback = _flip
        return btn


_GS_FMT_EMOJI = {"t20": "⚡", "odi": "🏟️", "test": "🔴", "custom": "🔧"}
