"""The innings break runs once, even when it is triggered twice.

handle_innings_end waits for the innings graphic on the render pool. If `cv resume`
(or a second button press) calls it again during that wait, the second call must not
post the innings break again, rebuild the second innings or roll the rain again.

Run: python3 tools/innings_end_test.py
"""
import asyncio
import io
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.chdir(ROOT)
os.environ.setdefault("CRICVERSE_STATS_LOCAL_ONLY", "1")
os.environ["MONGO_URI"] = ""

import bot as B  # noqa: E402
from cricverse.match import flow  # noqa: E402

PASS = FAIL = 0


def ok(cond, label):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  ok   {label}")
    else:
        FAIL += 1
        print(f"  FAIL {label}")


class _Stop(Exception):
    """Ends the run right after the innings-break post."""


class _Channel:
    def __init__(self):
        self.posts = []

    async def send(self, content=None, **kwargs):
        self.posts.append(content or "")


class _Ctx:
    def __init__(self, channel):
        self.channel = channel


def team(prefix):
    players = [{"name": f"{prefix}_B{i}", "bat": 80 - i, "bowl": 20, "role": "Batter",
                "archetype": "Standard"} for i in range(6)]
    players += [{"name": f"{prefix}_S{i}", "bat": 25, "bowl": 80 - i, "role": "Bowler_Spin_Off",
                 "archetype": "Standard"} for i in range(5)]
    return {"name": prefix, "players": players, "color": "#333333", "subs": []}


def new_match(**flags):
    t1, t2 = team("HOME"), team("AWAY")
    m = B.CricketMatch("P1", None, 1, None, t1, t2, 5, "Flat", "Clear")
    m.innings1 = B.InningsState(t1, t2)
    m.current_innings = m.innings1
    m.current_innings_num = 1
    for k, v in flags.items():
        setattr(m, k, v)
    return m


def run(match, *, fail_render=False, calls=2):
    """Call handle_innings_end `calls` times at once; return (posts, rebuilds, renders)."""
    seen = {"rebuilds": 0, "renders": []}
    channel = _Channel()

    async def slow_render(fn, *args, **kwargs):
        seen["renders"].append(getattr(fn, "__name__", str(fn)))
        await asyncio.sleep(0.05)          # the wait in the render queue
        if fail_render:
            raise RuntimeError("render failed")
        if fn.__name__ == "_career_summary_image":
            return None
        return io.BytesIO(b"png")

    def rebuild(m):
        seen["rebuilds"] += 1
        return m.innings1

    async def stop(*args, **kwargs):
        raise _Stop()

    saved = {k: getattr(flow, k) for k in ("run_render", "build_second_innings",
                                           "render_full_scorecard_embed", "_maybe_send_tbecs_ads")}
    flow.run_render = slow_render
    flow.build_second_innings = rebuild
    flow.render_full_scorecard_embed = lambda m, n: None
    flow._maybe_send_tbecs_ads = stop
    try:
        async def both():
            return await asyncio.gather(*(flow.handle_innings_end(_Ctx(channel), match)
                                          for _ in range(calls)), return_exceptions=True)
        results = asyncio.run(both())
    finally:
        for k, v in saved.items():
            setattr(flow, k, v)
    posts = [p for p in channel.posts if "Innings 1 Complete" in p]
    return posts, seen["rebuilds"], seen["renders"], results


def main():
    posts, rebuilds, renders, _ = run(new_match())
    ok(len(posts) == 1, f"two calls during the render post the innings break once ({len(posts)})")
    ok(rebuilds == 1, f"two calls build the second innings once ({rebuilds})")

    _, _, renders, _ = run(new_match(), calls=1)
    ok("_career_summary_image" not in renders,
       f"a non-career match does not queue the career summary render ({renders})")
    ok(renders == ["generate_final_score_image"], f"it renders the final score image once ({renders})")

    m = new_match()
    _, rebuilds, _, results = run(m, fail_render=True, calls=1)
    ok(isinstance(results[0], RuntimeError) and rebuilds == 0, "a failed render stops that call")
    posts, rebuilds, _, _ = run(m, calls=1)
    ok(len(posts) == 1 and rebuilds == 1, "after a failed render the innings break can be retried")

    if FAIL:
        print(f"\n{FAIL} CHECK(S) FAILED, {PASS} passed")
        sys.exit(1)
    print(f"\nALL {PASS} CHECKS PASSED")


if __name__ == "__main__":
    main()
