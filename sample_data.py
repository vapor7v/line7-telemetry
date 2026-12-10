"""Builds the SAMPLE run shown in Review mode when no real run exists yet.

This is generated data, not a recording. It is stored with source "sample" and the dashboard
labels it as such. It has 12 deprotection cycles; from cycle 8 the peaks widen and shrink so the
width and area flags have something to show, and one cycle has a single-sample spike.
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
    rows.sort(key=lambda r: r[0])
    return rows
