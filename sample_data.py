"""Builds the SAMPLE run shown in Review mode when no real run exists yet.

This is generated data, not a recording. It is stored with source "sample" and the dashboard
labels it as such. It has 12 deprotection cycles; from cycle 8 the peaks widen and shrink so the
width and area flags have something to show, and one cycle has a single-sample spike.
It also has generated top-down vessel camera statistics (brightness, motion, state, bubbles) so the camera panel has
something to show before a real camera is connected. They tell no process story.
"""
import math
import random


def generate(seed=7, cycles=12, period=100.0):
    rng = random.Random(seed)
    rows = []                                   # (t, sensor, channel, value, quality)
    total = cycles * period + 20
    # Fmoc-UV at 4 Hz
    n = int(total * 4)
    for i in range(n):
        t = i * 0.25
        k = int(t // period)
        tp = k * period + 30
        sigma = 4.0 if k < 7 else 4.0 + 0.9 * (k - 6)
        amp = 1.10 if k < 7 else 1.10 - 0.07 * (k - 6)
        dt = t - tp
        s = sigma if dt < 0 else sigma * 1.7
        shape = math.exp(-0.5 * (dt / s) ** 2) if abs(dt) < 8 * s else 0.0
        a365 = 0.02 + amp * shape + rng.gauss(0, 0.003)
        a460 = 0.01 + 0.22 * amp * shape + rng.gauss(0, 0.002)
        if k == 2 and abs(t - (tp + 9.0)) < 0.13:
            a365 += 0.45                          # one bubble-like spike
        rows.append((t, "fmoc_uv", "abs_365", round(a365, 4), "ok"))
        rows.append((t, "fmoc_uv", "abs_460", round(a460, 4), "ok"))
    # Load cell at 5 Hz: one addition per cycle, rising over 4 s, then steady
    level = 0.0
    n = int(total * 5)
    for i in range(n):
        t = i * 0.2
        k = int(t // period)
        t0 = k * period + 5
        add = 300.0 + 12 * k
        into = (t - t0) / 4.0
        part = 0.0 if into <= 0 else (1.0 if into >= 1 else into * into * (3 - 2 * into))
        w = 150.0 + sum((300.0 + 12 * j) for j in range(k)) + add * part
        rows.append((t, "loadcell_disp", "weight_raw", round(w + rng.gauss(0, 0.8), 1), "ok"))
    rows.extend(_camera(rng, cycles, period, total))
    rows.sort(key=lambda r: r[0])
    return rows


def _camera(rng, cycles, period, total):
    """Top-down vessel camera raw statistics, one reading per second (generated, not a recording).

    Deliberately plain: brightness wanders slightly around a constant, and motion is high during an
    invented 'mixing' window of each cycle. It carries no process story. One short glare event is rejected by the
    quality gate (shown as a gap).
    """
    out = []
    mot = 2.0
    for t in range(0, int(total)):
        k = min(cycles - 1, t // int(period))
        tc = t - k * period
        tmot = 50.0 if 8 <= tc < 62 else 2.0
        mot += (tmot - mot) * (1 - math.exp(-1.0 / 2.0))
        bright = 70.0 + 3.0 * math.sin(t / 37.0) + rng.gauss(0, 0.4)
        mo = min(100.0, max(0.0, mot + (rng.gauss(0, 7.0) if mot > 20 else rng.gauss(0, 0.8))))
        q = "glare" if (k == 5 and 44 <= tc < 47) else "ok"
        if q != "ok":
            bright += 22.0
        st, bub = _state(k, tc, t)
        for ch, v in (("brightness_l", bright), ("motion", mo), ("state", st), ("bubbles", bub)):
            out.append((float(t), "cam_vessel", ch, round(v, 2), q))
    return out


def _state(k, tc, t):
    """Invented state sequence, to show what a state strip would look like. Codes follow config.json camera.states:
    0 no vessel, 1 empty, 2 dry resin, 3 wet resin, 4 liquid, 5 foam. Bubbles are 0 or 1.
    """
    if k == 0 and tc < 3:
        return 0, 0
    if k == 0 and tc < 6:
        return 1, 0
    if k == 0 and tc < 8:
        return 2, 0
    if tc < 8:
        return 3, 0                                  # resin wet from the previous cycle
    if tc < 62:
        foam = 30 <= tc < 40 or (k >= 7 and 50 <= tc < 56)
        bubbles = 1 if 20 <= tc < 58 else 0
        return (5 if foam else 4), bubbles           # liquid over the resin, some foam while mixing
    if tc < 76:
        return 3, 0                                  # drained: resin wet, no free liquid
    if tc < 95:
        return 4, 1 if 80 <= tc < 88 else 0          # wash
    return 3, 0
