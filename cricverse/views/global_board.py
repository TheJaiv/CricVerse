"""Global stats board view."""
import discord
from core import global_stats as gstats
from cricverse.stats_boards import GS_BOARDS, _GS_FMT_EMOJI, _GS_FMT_LABELS, build_gs_board_embed


class GlobalBoardView(discord.ui.View):
    """cv gs leaderboard - format filter on top, stat category dropdown below."""
    def __init__(self):
        super().__init__(timeout=600)
        self.cat, self.fmt = "runs", None   # fmt None = all formats combined

        self.fmt_select = discord.ui.Select(
            placeholder="🌐 Pick a format…", row=0,
            options=[discord.SelectOption(label="All Formats", value="all", emoji="🌐", default=True)]
                    + [discord.SelectOption(label=_GS_FMT_LABELS[k].title(), value=k, emoji=_GS_FMT_EMOJI[k])
                       for k in gstats.FORMATS],
        )
        self.fmt_select.callback = self._pick_fmt
        self.add_item(self.fmt_select)

        self.cat_select = discord.ui.Select(
            placeholder="📊 Pick a leaderboard…", row=1,
            options=[discord.SelectOption(label=lbl, value=key, emoji=em, default=(key == "runs"))
                     for key, (lbl, em, _n, _k) in GS_BOARDS.items()],
        )
        self.cat_select.callback = self._pick_cat
        self.add_item(self.cat_select)

    # NOTE: named _rerender because discord.py's View defines a private _refresh(components)
    # that the gateway calls on every message edit - overriding it breaks the view store.
    async def _rerender(self, interaction, select):
        for o in select.options:   # keep the picked entry shown in the closed dropdown
            o.default = o.value == select.values[0]
        await interaction.response.edit_message(embed=build_gs_board_embed(self.cat, self.fmt), view=self)

    async def _pick_fmt(self, interaction: discord.Interaction):
        v = self.fmt_select.values[0]
        self.fmt = None if v == "all" else v
        await self._rerender(interaction, self.fmt_select)

    async def _pick_cat(self, interaction: discord.Interaction):
        self.cat = self.cat_select.values[0]
        await self._rerender(interaction, self.cat_select)
