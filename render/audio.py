#!/usr/bin/env python3
"""Synthesises audio_raw.wav from cues.json (exported by scene.html so picture and sound share one timeline).
120 BPM: tight kick/clap/hat kit under plucked chords, a drop-out and sub-bass fall on the archetype cut, and a chord swell on the outro."""
import argparse
import json
import os
import sys
import wave

try:
    import numpy as np
except ImportError:
    print("numpy not installed; skipping synthesized audio track (pip install numpy to enable).", file=sys.stderr)
    sys.exit(2)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cues", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "cues.json"))
    ap.add_argument("--out", default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "audio_raw.wav"))
    args = ap.parse_args()

    C = json.load(open(args.cues))
    SR = 48000
    T = C["T"]
    END = C["duration"]
    BEAT = 60 / C["bpm"]
    n = int(END * SR)
    t = np.arange(n) / SR
    rng = np.random.default_rng(2026)
    pad, mus, drm, fx = (np.zeros((n, 2)) for _ in range(4))
    hz = lambda m: 440 * 2 ** ((m - 69) / 12)
    ax = lambda L: np.arange(int(L * SR)) / SR

    def shape(x, H):
        f = np.fft.rfftfreq(len(x), 1 / SR)
        return np.fft.irfft(np.fft.rfft(x) * H(f), len(x))

    lp = lambda x, fc: shape(x, lambda f: 1 / np.sqrt(1 + (f / fc) ** 4))
    hp = lambda x, fc: shape(x, lambda f: (f / fc) ** 2 / np.sqrt(1 + (f / fc) ** 4))
    bp = lambda x, lo, hi: shape(x, lambda f: np.exp(-((np.log(np.maximum(f, 1)) - np.log((lo * hi) ** 0.5)) / np.log(hi / lo)) ** 2 * 2))
    noise = lambda L: rng.standard_normal(int(L * SR))

    def add(buf, s, at, g, pan=0.0):
        i = int(round(at * SR))
        if i < 0:
            s = s[-i:]
            i = 0
        s = s[: max(0, n - i)]
        buf[i : i + len(s), 0] += s * g * np.cos((pan + 1) * np.pi / 4) * 1.414
        buf[i : i + len(s), 1] += s * g * np.sin((pan + 1) * np.pi / 4) * 1.414

    y = ax(0.34)
    KICK = np.sin(2 * np.pi * (47 * y + 115 * 0.022 * (1 - np.exp(-y / 0.022)))) * np.exp(-y / 0.11) * np.minimum(1, y / 0.0008)
    KICK[:240] += hp(noise(0.005), 2500) * np.linspace(0.35, 0, 240)
    y = ax(0.2)
    CLAP = bp(noise(0.2), 900, 4200) * (np.exp(-y / 0.045) + 0.7 * np.exp(-((y - 0.011) / 0.003) ** 2) + 0.6 * np.exp(-((y - 0.022) / 0.003) ** 2))
    hat = lambda d: hp(noise(d * 6), 7500) * np.exp(-ax(d * 6) / d)
    y = ax(0.09)
    RIM = (np.sin(2 * np.pi * 1720 * y) + 0.6 * np.sin(2 * np.pi * 2510 * y)) * np.exp(-y / 0.011)

    def pluck(m, d=0.16, L=0.7, br=5):
        y = ax(L)
        f = hz(m)
        return sum(np.sin(2 * np.pi * f * h * y) * np.exp(-y / (d / (1 + 0.45 * (h - 1)))) / h for h in range(1, br + 1)) * np.minimum(1, y / 0.0015)

    def bass(m, L=0.3):
        y = ax(L)
        f = hz(m)
        return np.tanh(1.6 * (np.sin(2 * np.pi * f * y) + 0.35 * np.sin(4 * np.pi * f * y))) * np.minimum(1, y / 0.003) * np.clip((L - y) / 0.05, 0, 1) * np.exp(-y / 0.35)

    DM, BM, G, A = (38, [62, 66, 69, 73]), (35, [62, 66, 69, 71]), (31, [62, 67, 71, 74]), (33, [61, 64, 69, 73])
    LOOP = [DM, BM, G, A]
    order = ["hook", "tools", "nums", "chart", "arc", "arch", "quotes", "cta"]
    bounds = [T[k] for k in order] + [END]
    P = {
        "hook": ([0, 6, 8], [4, 12], 1, 1, 0.8),
        "tools": ([0, 6, 8, 14], [4, 12], 2, 1, 1.0),
        "nums": ([0, 3, 8, 11], [4, 12], 2, 1, 1.0),
        "chart": ([0, 4, 8, 12], [4, 12], 2, 1, 0.9),
        "arc": ([0, 4, 8, 12, 14], [4, 12], 2, 1, 1.0),
        "arch": ([], [], 0, 0, 0.0),
        "quotes": ([0, 6, 10], [4, 12], 1, 1, 0.75),
        "cta": ([0, 4, 8, 12], [4, 12], 2, 1, 1.0),
    }
    S16 = BEAT / 4
    kicks = []
    for k, name in enumerate(order):
        a, b = bounds[k], bounds[k + 1]
        kp, cp, ht, bs, lv = P[name]
        steps = int(round((b - a) / S16))
        for i in range(steps):
            at = a + i * S16
            p = i % 16
            if name == "arc" and b - at <= 0.5:
                continue
            if name == "cta" and at > END - 2.05:
                continue
            if p in kp:
                add(drm, KICK, at, 0.8)
                kicks.append(at)
            if p in cp:
                add(drm, CLAP, at, 0.24)
                add(drm, RIM, at, 0.07, 0.25)
            if ht and (i % 2 == 0 or (ht > 1 and p in (3, 7, 11, 13, 15))):
                add(drm, hat(0.045 if p % 8 == 6 else 0.014), at, (0.13 if p % 4 == 2 else 0.07) * (1 if ht > 1 else 0.8), 0.3 if p % 4 == 2 else -0.25)
            root, ch = LOOP[(i // 8) % 4]
            if bs and p % 8 in (0, 3, 6):
                add(mus, bass(root + (12 if root < 33 else 0) + (12 if p % 8 == 6 else 0)), at, 0.27)
            if lv and p in (0, 3, 6, 10, 13):
                for j, m in enumerate(ch):
                    add(mus, pluck(m, 0.11 if p else 0.2), at, 0.055 * lv, (j - 1.5) * 0.3)
            if lv and name in ("nums", "arc", "cta", "tools") and i % 2 == 1:
                add(mus, pluck(ch[(i // 2) % 4] + 12, 0.08, 0.4, 3), at, 0.035, 0.5 * np.sin(i))

    def chord(ms, a, b, att, rel, g, fc):
        i0, i1 = max(0, int(a * SR)), min(n, int(b * SR))
        x = t[i0:i1]
        env = np.clip((x - a) / att, 0, 1) ** 1.5 * np.clip((b - x) / rel, 0, 1)
        for m in ms:
            for side, det in ((0, -0.07), (1, 0.07)):
                f = hz(m + det)
                pad[i0:i1, side] += lp(sum(np.sin(2 * np.pi * f * h * x + rng.random() * 6.28) / h for h in range(1, 7)), fc) * env * g

    for a, b in ((0, T["arc"] + 5.0), (T["quotes"], T["cta"])):
        for i, at in enumerate(np.arange(a, b, 2 * BEAT)):
            _, ch = LOOP[i % 4]
            chord(ch, at - 0.05, min(at + 2 * BEAT + 0.2, b), 0.15, 0.25, 0.018, 1300)
    chord([38, 50, 57, 62, 66], T["arch"] + 0.6, T["quotes"] + 0.1, 1.6, 0.4, 0.03, 700)

    pen = [74, 76, 78, 81, 83, 86, 88, 90]
    pc = 0
    for c in C["cues"]:
        k, at, g = c["type"], c["t"], c["g"]
        if k == "whoosh":
            y = ax(0.6)
            e = np.where(y < 0.42, (y / 0.42) ** 3, np.exp(-(y - 0.42) / 0.05))
            add(fx, bp(noise(0.6), 500, 3800) * e, at - 0.42, 0.22 * g, -0.3)
            add(fx, bp(noise(0.6), 1500, 7000) * e, at - 0.4, 0.1 * g, 0.35)
        elif k in ("impact", "thump"):
            y = ax(1.3)
            add(fx, np.sin(2 * np.pi * (44 * y + 60 * 0.05 * (1 - np.exp(-y / 0.05)))) * np.exp(-y / 0.3) * np.minimum(1, y / 0.002), at, 0.6 * g)
            if k == "impact":
                add(fx, hp(noise(0.9), 3000) * np.exp(-ax(0.9) / 0.2), at, 0.10 * g)
        elif k == "drop":
            y = ax(3.4)
            f = 32 + 63 * np.exp(-y / 0.42)
            add(fx, np.tanh(1.7 * np.sin(2 * np.pi * np.cumsum(f) / SR)) * np.exp(-y / 1.15) * np.minimum(1, y / 0.002), at, 0.72 * g)
            add(fx, CLAP, at, 0.4)
            add(fx, hp(noise(2.2), 1800) * np.exp(-ax(2.2) / 0.5), at, 0.11)
            for i, m in enumerate((62, 69, 74, 78)):
                add(fx, pluck(m, 0.7, 2.5, 4), at + 0.25 + i * 0.125, 0.07, (i - 1.5) * 0.4)
            for b in (1.5, 2.5, 3.5):
                add(drm, RIM, at + b, 0.12, 0.3)
            for b in (2, 3):
                add(drm, KICK, at + b, 0.6)
            add(drm, CLAP, at + 4 - 0.25, 0.12)
            add(drm, CLAP, at + 4.25, 0.2)
        elif k == "slap":
            pc += 3
            add(fx, RIM, at, 0.16 * g)
            add(fx, bp(noise(0.09), 700, 3600) * np.exp(-ax(0.09) / 0.016), at, 0.3 * g)
            add(fx, pluck(pen[pc % 8], 0.12, 0.5, 3), at, 0.1 * g, 0.35 * np.sin(pc))
        elif k == "pop":
            pc += 1
            add(fx, pluck(pen[pc % 8], 0.1, 0.45, 3), at, 0.11 * g, 0.3 * np.sin(pc))
            add(fx, RIM, at, 0.08 * g)
        elif k in ("tick", "key"):
            L = 0.05
            add(fx, bp(noise(L), *((1400, 4600) if k == "key" else (3000, 9500))) * np.exp(-ax(L) / 0.006), at, 0.3 * g * (0.8 + 0.4 * rng.random()), 0.4 * (rng.random() - 0.5))
        elif k == "enter":
            add(fx, bp(noise(0.15), 400, 2600) * np.exp(-ax(0.15) / 0.02), at, 0.42)
            add(fx, KICK, at, 0.35)
        elif k == "riser":
            y = ax(1.6)
            add(fx, bp(noise(1.6), 1200, 8000) * (y / 1.6) ** 3, at, 0.2)
            add(fx, np.sin(2 * np.pi * np.cumsum(220 * 2 ** (y / 1.6 * 1.5)) / SR) * (y / 1.6) ** 3, at, 0.06)
        elif k == "swell":
            chord([50, 57, 62, 66, 69, 74], at - 0.1, END + 0.2, 1.8, 0.9, 0.03, 2200)
        elif k == "chime":
            for j, m in enumerate((74, 78, 81, 86, 90)):
                add(fx, pluck(m, 0.5, 2, 3), at + j * BEAT / 4, 0.09, (j - 2) * 0.3)

    for j, m in enumerate((38, 50, 57, 62, 66, 69, 74)):
        add(mus, pluck(m, 0.9, 2.0, 4), END - 2, 0.09, (j - 3) * 0.2)
    add(drm, KICK, END - 2, 0.8)
    kicks.append(END - 2)

    duck = np.ones(n)
    for k in kicks:
        i = int(k * SR)
        y = ax(0.22)
        m = min(len(y), n - i)
        duck[i : i + m] = np.minimum(duck[i : i + m], 1 - 0.45 * np.exp(-y[:m] / 0.07))
    d = int(BEAT * 0.75 * SR)
    wet = fx + mus
    for g, k in ((0.17, 1), (0.07, 2)):
        e = np.zeros_like(wet)
        e[d * k :] = wet[: -d * k, :: (-1) ** k]
        mus += hp(e.sum(1), 350)[:, None] * g * 0.5
    mix = pad * duck[:, None] + mus * duck[:, None] + drm * 0.8 + fx
    mix *= np.clip((END - t) / 0.5, 0, 1)[:, None]
    mix /= np.percentile(np.abs(mix), 99.9)
    mix = np.tanh(mix * 0.95)
    mix *= 10 ** (-2 / 20) / np.abs(mix).max()

    with wave.open(args.out, "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes((mix * 32767).astype("<i2").tobytes())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
