"""Adds the prefix-command cogs to the bot."""
from cricverse.cogs.admin import AdminCog
from cricverse.cogs.match import MatchCog
from cricverse.cogs.stats import StatsCog
from cricverse.cogs.draft import DraftCog
from cricverse.cogs.career import CareerCog
from cricverse.cogs.tournament import TournamentPrefixCog


async def add_prefix_cogs(bot):
    """AdminCog goes first: its __init__ binds the help command, as PrefixCog's did."""
    await bot.add_cog(AdminCog(bot))
    await bot.add_cog(MatchCog(bot))
    await bot.add_cog(StatsCog(bot))
    await bot.add_cog(DraftCog(bot))
    await bot.add_cog(CareerCog(bot))
    await bot.add_cog(TournamentPrefixCog(bot))
