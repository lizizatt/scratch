"""First-principles model of a detented slot reel (units: slots, seconds).

Mirrors physStep() in src/slot_game.cpp. A real reel is a rotating inertia with
  - a leaf-spring flapper riding a ratchet of one tooth per slot  -> periodic detent torque
  - bearing friction (Coulomb) and an eddy/air/grease drag (viscous), stronger when slow

   x'' = -A sin(2 pi x) - b x' - LOW_B x'/(1 + x'^2/4) - C x'/(|x'| + 0.05)

Wells sit on integers (a slot centred); hump tops at n + 0.5 (the click).
Usage: python tools/reel_physics_model.py [--plot out.png]
"""
import argparse
import math
import random

DT = 1.0 / 480.0
A = 9.0
LOW_B = 3.0
C = 1.0
MAX_STEPS = 2400


def step(x, v, b):
    a = (-A * math.sin(2 * math.pi * x) - b * v
         - LOW_B * v / (1 + v * v * 0.25)
         - C * v / (abs(v) + 0.05))
    v += a * DT
    x += v * DT
    return x, v


def settled(x, v):
    return abs(v) < 0.04 and abs(x - round(x)) < 0.03


def coast(x, v, b, trace=False):
    xs = []
    for i in range(MAX_STEPS):
        x, v = step(x, v, b)
        if trace:
            xs.append((i * DT, x, v))
        if settled(x, v):
            break
    return round(x), i * DT, xs


def plan(x0, v0, rng):
    """Same search as SlotGame::planBrake: tune viscous drag so the reel lands 7-9 slots away."""
    target = 7.0 + rng.randrange(3)
    b = v0 / target
    for _ in range(6):
        n, _, _ = coast(x0, v0, b)
        d = n - x0
        if 6.2 <= d <= 9.8:
            return b, n
        b = min(6.0, max(0.5, b * d / target)) if d > 0.5 else min(6.0, b * 2)
    return b, coast(x0, v0, b)[0]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--plot")
    args = ap.parse_args()
    rng = random.Random(7)

    times, dists, humps_last, rocks = [], [], [], []
    for _ in range(400):
        x0 = rng.uniform(0, 16)
        v0 = 14 + rng.random() * 2
        b, n = plan(x0, v0, rng)
        _, t, tr = coast(x0, v0, b, trace=True)
        times.append(t)
        dists.append(n - x0)
        # direction reversals = visible rocks in the final well
        sgn = [1 if s[2] > 0 else -1 for s in tr if abs(s[2]) > 0.05]
        rocks.append(sum(1 for a, c in zip(sgn, sgn[1:]) if a != c))
    print(f"coast time  mean {sum(times)/len(times):.2f}s  min {min(times):.2f}  max {max(times):.2f}")
    print(f"coast dist  mean {sum(dists)/len(dists):.2f}  min {min(dists):.2f}  max {max(dists):.2f}")
    hist = {}
    for r in rocks:
        hist[r] = hist.get(r, 0) + 1
    print("direction reversals (rock-backs) histogram:", dict(sorted(hist.items())))

    if args.plot:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        fig, axs = plt.subplots(2, 1, figsize=(9, 6), sharex=True)
        rng = random.Random(3)
        for k in range(6):
            x0 = rng.uniform(0, 16)
            b, n = plan(x0, 15.0, rng)
            _, _, tr = coast(x0, 15.0, b, trace=True)
            t = [s[0] for s in tr]
            axs[0].plot(t, [s[1] - x0 for s in tr])
            axs[1].plot(t, [s[2] for s in tr])
        axs[0].set_ylabel("travel (slots)")
        axs[1].set_ylabel("speed (slots/s)")
        axs[1].set_xlabel("time since brake (s)")
        axs[1].axhline(0, color="k", lw=0.5)
        fig.tight_layout()
        fig.savefig(args.plot, dpi=110)
        print("wrote", args.plot)


if __name__ == "__main__":
    main()
