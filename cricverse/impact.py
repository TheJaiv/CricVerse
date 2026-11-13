"""Over-break impact player offer."""
import discord
import asyncio
from cricverse.guards import _touch_channel
from cricverse.models.match import CricketMatch, InningsState, _is_bot_uid
from cricverse.sim import apply_impact_plan, plan_ai_impact_swaps
from cricverse.views.setup import _role_short
from cricverse.help import ImpactPlayerSelectView



# ---- Auto Impact Player: the over-break offer ----
# The AI tactic works out the swap (plan_ai_impact_swaps); a side run by a real manager is
# ASKED before it happens instead of having it done to them. The sim loop is paused while
# the offer is up, so the answer lands before the next over is bowled.
AI_IMPACT_DECIDE_SECS = 10   # no answer in this long = no swap
AI_IMPACT_EDIT_SECS = 60     # extra grace once "Edit" is clicked and the picker is open

class _AutoImpactEditView(ImpactPlayerSelectView):
    """The normal manual swap picker, wired to release the paused sim loop the moment the
    manager confirms their own choice."""
    def __init__(self, match: CricketMatch, team_id: int, done_evt: asyncio.Event):
        super().__init__(match, team_id)
        self._done_evt = done_evt

    async def confirm_cb(self, interaction: discord.Interaction):
        try:
            await super().confirm_cb(interaction)
        finally:
            self._done_evt.set()

class AutoImpactPromptView(discord.ui.View):
    """The 10-second offer itself. Timing is driven by the sim loop (asyncio.wait_for on
    `decided`), not by the View's own timeout, because clicking Edit has to extend it."""
    def __init__(self, match: CricketMatch, plan, uid: int):
        super().__init__(timeout=None)
        self.match = match
        self.plan = plan
        self.uid = uid
        self.decision = None
        self.decided = asyncio.Event()
        self.edit_done = asyncio.Event()

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.uid and interaction.user.id != getattr(self.match, "manager_id", None):
            await interaction.response.send_message("❌ That's not your team's impact call.", ephemeral=True)
            return False
        return True

    @discord.ui.button(label="Make the Swap", style=discord.ButtonStyle.success, emoji="✅")
    async def confirm_swap(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer()
        self.decision = "yes"
        self.decided.set()
        self.stop()

    @discord.ui.button(label="Edit Swap", style=discord.ButtonStyle.primary, emoji="✏️")
    async def edit_swap(self, interaction: discord.Interaction, button: discord.ui.Button):
        # Don't stop() here - the loop stays paused until the picker is confirmed or the
        # edit grace runs out.
        self.decision = "edit"
        self.decided.set()
        try:
            await interaction.response.send_message(
                "🔄 **Pick your own swap** (the over is on hold):",
                view=_AutoImpactEditView(self.match, self.plan["team_num"], self.edit_done),
                ephemeral=True)
        except Exception:
            # Picker couldn't open (dead interaction token, no legal player to swap out).
            # Release the over immediately instead of stalling it for the whole edit grace.
            self.edit_done.set()

    @discord.ui.button(label="Skip", style=discord.ButtonStyle.secondary, emoji="❌")
    async def skip_swap(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer()
        self.decision = "no"
        self.decided.set()
        self.stop()

def _impact_manager_uid(match: CricketMatch, team_num: int):
    """The real Discord manager of this side, or None when nobody is running it (vs-AI
    opponent, tournament sims which use placeholder ids 0, club bots on negative ids).
    A side with no manager keeps the old behaviour: the AI just makes the swap."""
    uid = match.p1_id if team_num == 1 else match.p2_id
    if not uid or uid <= 0 or _is_bot_uid(uid):
        return None
    return uid

def _impact_plan_embed(match: CricketMatch, plan):
    team = match.team1 if plan["team_num"] == 1 else match.team2
    inp = plan["in_player"]
    out_p = next((p for p in team["players"] if p["name"] == plan["out_name"]), None)
    e = discord.Embed(
        title="🤖 AI TACTIC — Impact Player?",
        description=f"**{team['name']}** — the moment to use the Impact Player is now, {plan['reason']}.",
        color=discord.Color.orange())

    # Role only - player ratings stay hidden, same as the manual swap picker.
    def _line(p):
        return f"*{_role_short(p)}*" if p else "—"

    e.add_field(name="🚪 GOING OUT", value=f"**{plan['out_name']}**\n{_line(out_p)}", inline=True)
    e.add_field(name="✅ COMING IN", value=f"**{inp['name']}**\n{_line(inp)}", inline=True)
    e.set_footer(text=f"{AI_IMPACT_DECIDE_SECS}s to decide — no answer means no swap. The over waits.")
    return e

async def _offer_impact_plan(channel, match: CricketMatch, innings: InningsState, plan, uid: int):
    """Put one planned swap to its manager and act on the answer. Blocks the calling sim
    loop for at most AI_IMPACT_DECIDE_SECS (plus the edit grace if they choose to edit)."""
    team_num = plan["team_num"]
    view = AutoImpactPromptView(match, plan, uid)
    try:
        msg = await channel.send(f"<@{uid}>", embed=_impact_plan_embed(match, plan), view=view)
    except Exception:
        return   # can't ask - leave the impact unused rather than forcing it on them

    async def _close():
        try:
            await msg.edit(view=None)
        except Exception:
            pass

    def _decline():
        setattr(match, f"t{team_num}_impact_declined_inn", match.current_innings_num)

    try:
        await asyncio.wait_for(view.decided.wait(), timeout=AI_IMPACT_DECIDE_SECS)
    except asyncio.TimeoutError:
        view.stop()
        _decline()
        await _close()
        await channel.send("⏳ **No answer in time — Impact Player NOT used.** Play resumes. (`/impactplayer` still works whenever you want it.)")
        return

    await _close()

    if view.decision == "yes":
        line = apply_impact_plan(match, innings, plan)
        if line:
            await channel.send(line)
        return

    if view.decision == "no":
        _decline()
        await channel.send("❌ **Impact held back** — no swap this innings.")
        return

    # Edit: the picker is open, hold the over a little longer for their own choice.
    try:
        await asyncio.wait_for(view.edit_done.wait(), timeout=AI_IMPACT_EDIT_SECS)
    except asyncio.TimeoutError:
        _decline()
        await channel.send("⏳ **Impact edit timed out** — play resumes. Use `/impactplayer` when you've decided.")
    view.stop()

async def run_over_break_impact(channel, match: CricketMatch, innings: InningsState):
    """Over-boundary hook for the sim loops. AI-run sides swap silently exactly as before;
    a side with a real manager is offered the swap first."""
    for plan in plan_ai_impact_swaps(match, innings):
        uid = _impact_manager_uid(match, plan["team_num"])
        if uid is None:
            line = apply_impact_plan(match, innings, plan)
            if line:
                await channel.send(line)
            continue
        await _offer_impact_plan(channel, match, innings, plan, uid)
        _touch_channel(channel.id)   # the pause is deliberate - don't let the reaper count it as idle
