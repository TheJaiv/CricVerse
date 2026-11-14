"""Pitch and weather embeds."""
import asyncio
import discord
from core import conditions_stats as cstats
from cricverse.stats_boards import _GS_FMT_EMOJI, _GS_FMT_LABELS


# ---- Pitch x Weather conditions embeds (data from core/conditions_stats.py) ----
_COND_WEATHER_EMOJI = {
    "Clear": "☀️", "Cloudy": "⛅", "Overcast": "☁️", "Humid": "🌫️", "Dry Heat": "🏜️",
    "Windy": "🌬️", "Light Rain": "🌦️", "Drizzle": "🌧️", "Heavy Rain": "⛈️", "Thunderstorm": "🌩️",
}


def _cond_bowling_line(s):
    """Pace-vs-spin damage line for a summary dict, or None if no bowling data."""
    v = s["better_bowling"]
    if v == "-":
        return None
    verdict = "Even contest — pace and spin share it" if v == "Even" else f"**{v}** does more of the damage"
    return (f"Pace **{s['pace_wpm']:.1f}** wkts @ {s['pace_econ']:.1f} rpo · "
            f"Spin **{s['spin_wpm']:.1f}** wkts @ {s['spin_econ']:.1f} rpo\n→ {verdict}")


def _conditions_combo_embed(pitch, weather, fmt, s, show_toss=True):
    head = f"{_GS_FMT_EMOJI[fmt]} {_GS_FMT_LABELS[fmt]}"
    e = discord.Embed(
        title=f"🏏 {pitch}  ·  {_COND_WEATHER_EMOJI.get(weather, '')} {weather}",
        description=f"{head} · across **{s['matches']}** recorded match{'es' if s['matches'] != 1 else ''}.",
        color=0x16A34A)
    if s["is_test"]:
        e.add_field(name="Per innings", value=f"avg **{s['avg_inns']:.0f}/{s['avg_wkts']:.1f}**")
        e.add_field(name="Innings recorded", value=f"**{s['innings']}**")
        e.add_field(name="Innings totals", value=f"highest **{s['hi_total']}** · lowest **{s['lo_total']}**", inline=False)
    else:
        e.add_field(name="1st innings", value=f"avg **{s['i1_avg']:.0f}/{s['i1_wkts']:.1f}** · all out {s['i1_allout_pct']:.0f}%")
        e.add_field(name="2nd innings", value=f"avg **{s['i2_avg']:.0f}/{s['i2_wkts']:.1f}** · all out {s['i2_allout_pct']:.0f}%")
        # Toss/bat-first win% is a Server-Pro-only insight - excluded for everyone else.
        if show_toss:
            bat = max(0.0, 100.0 - s["chase_pct"] - s["tie_pct"])
            result = f"bat first **{bat:.0f}%** · chase **{s['chase_pct']:.0f}%**"
            if s["tie_pct"]:
                result += f" · ties {s['tie_pct']:.0f}%"
            e.add_field(name="Toss / result", value=result, inline=False)
        e.add_field(name="Totals", value=f"highest **{s['hi_total']}** · lowest **{s['lo_total']}**", inline=False)
    bowling = _cond_bowling_line(s)
    if bowling:
        e.add_field(name="Bowling", value=bowling, inline=False)
    return e


def _conditions_pitch_embed(pitch, fmt, overall, per_weather, show_toss=True):
    head = f"{_GS_FMT_EMOJI[fmt]} {_GS_FMT_LABELS[fmt]}"
    verdict = (f" · bowling: **{overall['better_bowling']}**"
               if overall["better_bowling"] not in ("-", "Even") else "")
    if overall["is_test"]:
        desc = (f"{head} · **{overall['matches']}** matches · avg innings "
                f"**{overall['avg_inns']:.0f}/{overall['avg_wkts']:.1f}**" + verdict)
    else:
        # bat-first win% is Server-Pro-only; excluded otherwise.
        toss = ""
        if show_toss:
            bat = max(0.0, 100.0 - overall["chase_pct"] - overall["tie_pct"])
            toss = f" · bat first **{bat:.0f}%**"
        desc = (f"{head} · **{overall['matches']}** matches · 1st inns avg **{overall['i1_avg']:.0f}/{overall['i1_wkts']:.1f}** · "
                f"2nd **{overall['i2_avg']:.0f}/{overall['i2_wkts']:.1f}**" + toss + verdict)
    e = discord.Embed(title=f"🏟️ {pitch} — conditions report", description=desc, color=0x1D4ED8)
    for weather, s in per_weather:
        if s["is_test"]:
            val = f"avg inns **{s['avg_inns']:.0f}/{s['avg_wkts']:.1f}**"
        else:
            val = f"1st **{s['i1_avg']:.0f}/{s['i1_wkts']:.1f}**"
            if show_toss:   # chase% is toss/win% info - pros only
                val += f" · chase {s['chase_pct']:.0f}%"
        if s["better_bowling"] not in ("-", "Even"):
            val += f" · {s['better_bowling']}"
        e.add_field(name=f"{_COND_WEATHER_EMOJI.get(weather, '')} {weather} ({s['matches']}m)", value=val)
    e.set_footer(text="conditions <pitch> <weather> for the full combo · buttons switch format")
    return e


def _conditions_overview_embed(fmt, rows):
    head = f"{_GS_FMT_EMOJI[fmt]} {_GS_FMT_LABELS[fmt]}"
    label = "avg inns" if fmt == "test" else "avg 1st inns"
    lines = [f"**{p}** — {m} match{'es' if m != 1 else ''} · {label} **{avg:.0f}**" for p, m, avg in rows]
    e = discord.Embed(
        title="🏟️ Pitch × Weather Tracker",
        description=f"{head}\n\n" + "\n".join(lines[:40]),
        color=0x1D4ED8)
    e.set_footer(text="conditions <pitch> for a breakdown · conditions <pitch> <weather> for a combo")
    return e


def _conditions_embed(pitch, weather, fmt, show_toss=True):
    """The right embed for the query scope in one format, or None if it has no data.
    show_toss gates the toss/bat-first win% (Server Pro only)."""
    if pitch is None:
        rows = cstats.overview(fmt)
        return _conditions_overview_embed(fmt, rows) if rows else None
    if weather is None:
        overall, per = cstats.pitch_summary(pitch, fmt)
        return _conditions_pitch_embed(pitch, fmt, overall, per, show_toss) if overall else None
    s = cstats.combo(pitch, weather, fmt)
    return _conditions_combo_embed(pitch, weather, fmt, s, show_toss) if s else None


class ConditionsView(discord.ui.View):
    """Format buttons under a cv conditions embed - flip between the formats that
    have data for this scope (mirrors GlobalPlayerCardView). show_toss (the invoker's
    Server-Pro status) is carried so re-renders keep the toss win% consistent."""
    def __init__(self, pitch, weather, active, avail, show_toss=True):
        super().__init__(timeout=600)
        self.pitch, self.weather, self.avail, self.show_toss = pitch, weather, avail, show_toss
        for fmt in avail:
            self.add_item(self._fmt_button(fmt, fmt == active))

    def _fmt_button(self, fmt, is_active):
        btn = discord.ui.Button(
            label=_GS_FMT_LABELS[fmt], emoji=_GS_FMT_EMOJI[fmt],
            style=discord.ButtonStyle.primary if is_active else discord.ButtonStyle.secondary,
            disabled=is_active)

        async def _flip(interaction: discord.Interaction, _f=fmt):
            emb = await asyncio.to_thread(_conditions_embed, self.pitch, self.weather, _f, self.show_toss)
            if emb is None:
                return await interaction.response.send_message("No data for that format.", ephemeral=True)
            await interaction.response.edit_message(
                embed=emb, view=ConditionsView(self.pitch, self.weather, _f, self.avail, self.show_toss))
        btn.callback = _flip
        return btn
