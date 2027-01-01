"""Checks the render pool: Pillow work runs on at most two worker threads, off the event loop.

Run: python3 tools/render_pool_test.py
"""
import asyncio
import contextvars
import os
import subprocess
import sys
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.chdir(ROOT)

PASS = FAIL = 0


def ok(cond, label):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  ok   {label}")
    else:
        FAIL += 1
        print(f"  FAIL {label}")


from core.render_pool import run_render  # noqa: E402


async def test_returns_value_and_kwargs():
    ok(await run_render(lambda a, b=0: a + b, 2, b=3) == 5, "returns fn(*args, **kwargs)")


async def test_runs_on_render_thread():
    name = await run_render(lambda: threading.current_thread().name)
    ok(name.startswith("render"), f"job runs on a render thread (got {name!r})")


async def test_at_most_two_at_once():
    lock = threading.Lock()
    state = {"now": 0, "peak": 0}

    def job():
        with lock:
            state["now"] += 1
            state["peak"] = max(state["peak"], state["now"])
        time.sleep(0.2)
        with lock:
            state["now"] -= 1

    t = time.perf_counter()
    await asyncio.gather(*(run_render(job) for _ in range(6)))
    took = time.perf_counter() - t
    ok(state["peak"] == 2, f"at most two renders at once (peak {state['peak']})")
    ok(took >= 0.55, f"six 0.2 s jobs on two workers take three rounds ({took:.2f} s)")


async def test_loop_stays_responsive():
    ticks = 0
    done = asyncio.Event()

    async def heartbeat():
        nonlocal ticks
        while not done.is_set():
            await asyncio.sleep(0.05)
            ticks += 1

    def busy():
        end = time.perf_counter() + 0.5
        n = 0
        while time.perf_counter() < end:
            n += 1
        return n

    hb = asyncio.create_task(heartbeat())
    await run_render(busy)
    done.set()
    await hb
    ok(ticks >= 5, f"event loop keeps running during a 0.5 s CPU-bound render ({ticks} ticks)")


async def test_error_reaches_caller():
    def bad():
        raise ValueError("table changed")

    try:
        await run_render(bad)
        ok(False, "exception reaches the awaiting caller")
    except ValueError as e:
        ok(str(e) == "table changed", "exception reaches the awaiting caller unchanged")


VAR = contextvars.ContextVar("VAR", default="unset")


async def test_context_vars_copied():
    VAR.set("from caller")
    ok(await run_render(VAR.get) == "from caller", "caller's contextvars are visible in the job")


def test_worker_count_from_env():
    for value, want in (("3", "3"), ("abc", "2"), ("0", "2"), (None, "2")):
        env = dict(os.environ)
        env.pop("CRICVERSE_RENDER_WORKERS", None)
        if value is not None:
            env["CRICVERSE_RENDER_WORKERS"] = value
        out = subprocess.run(
            [sys.executable, "-c", "import core.render_pool as p; print(p.RENDER_WORKERS)"],
            cwd=ROOT, env=env, capture_output=True, text=True, timeout=60,
        )
        got = out.stdout.strip()
        ok(got == want, f"CRICVERSE_RENDER_WORKERS={value!r} gives {want} workers (got {got!r} {out.stderr.strip()[-200:]})")


def test_cached_fonts_from_two_threads():
    from PIL import Image, ImageDraw, ImageFont
    from core.fonts import install_font_cache
    install_font_cache()

    def draw():
        im = Image.new("RGBA", (800, 100))
        ImageDraw.Draw(im).text((10, 10), "CricVerse 214/6 (20) RR 10.70", font=ImageFont.truetype("assets/fonts/DejaVuSans-Bold.ttf", 40), fill="white")
        return im.tobytes()

    want = draw()
    results, errors = [], []

    def worker():
        try:
            for _ in range(30):
                results.append(draw())
        except Exception as e:   # noqa: BLE001 - any error is the failure being tested for
            errors.append(repr(e))

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    ok(not errors, f"no errors drawing with cached fonts from two threads {errors[:1]}")
    ok(len(results) == 60 and all(r == want for r in results),
       "every image drawn on two threads matches one drawn alone")


def main():
    for test in (test_returns_value_and_kwargs, test_runs_on_render_thread, test_at_most_two_at_once,
                 test_loop_stays_responsive, test_error_reaches_caller, test_context_vars_copied):
        asyncio.run(test())
    test_worker_count_from_env()
    test_cached_fonts_from_two_threads()
    if FAIL:
        print(f"\n{FAIL} CHECK(S) FAILED, {PASS} passed")
        sys.exit(1)
    print(f"\nALL {PASS} CHECKS PASSED")


if __name__ == "__main__":
    main()
