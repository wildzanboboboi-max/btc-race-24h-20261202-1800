#!/usr/bin/env python3
"""Parameter search for btc-race-24h-20261202-1800 (dev tooling, not shipped
in the entry's runtime path; main.py carries the chosen constants).

Selection rule (same discipline as earlier editions of this series):
  1. dev gate: net PnL > 0 on this competition's dev window, with margin;
  2. then best worst-window PnL across the four real 24h windows, then total;
  3. max drawdown far under the 25% guardrail on every window;
  4. no parameter that only works at one exact value (neighbours checked).

Usage: python3 tune.py [oat|grid|stress]
"""
import copy
import sys

import backtest as bt

BARS = {name: bt.load_bars(path) for name, path in bt.WINDOWS.items()}
DEV = "dev-20261202-1800"
STRESS = [(k, s) for k in ("crash", "pump", "flat", "chop", "vshape", "grind") for s in (42, 7)]
STRESS_BARS = {(k, s): bt.synth_bars(k, seed=s) for (k, s) in STRESS}

BASE = dict(
    SLICES=[(5, 0.004), (10, 0.006), (15, 0.008), (20, 0.010), (30, 0.012), (45, 0.015)],
    SLICE_UNITS=150_000_000, VOL_MULT=2.5, TRAIL=0.002, RECOVERY=1.0,
    STOP=0.025, COOLDOWN=180, BRAKE_K=360, BRAKE_RET=-0.02, DD_BRAKE=0.03,
    LATE_CUTOFF=1440, MAX_SLIPPAGE_BPS=100,
)

mod = bt.load_bot_module()


def run_cfg(cfg):
    for k, v in cfg.items():
        setattr(mod, k, copy.deepcopy(v))
    out = {}
    for name, bars in BARS.items():
        out[name] = bt.Engine(bars).run(bt.BotAdapter(mod))
    return out


def score(out):
    pnls = [out[n]["pnl"] for n in BARS]
    return out[DEV]["pnl"], min(pnls), sum(pnls), max(out[n]["mdd"] for n in BARS)


def show(tag, cfg):
    out = run_cfg(cfg)
    dev, mn, tot, mdd = score(out)
    cells = "  ".join(f"{n.split('-',1)[-1][:13]:>13s} {out[n]['pnl']:+7.2f}/{out[n]['trades']:2d}t" for n in BARS)
    print(f"{tag:44s} dev {dev:+7.2f}  min {mn:+7.2f}  tot {tot:+7.2f}  mdd {100*mdd:4.2f}%  | {cells}")
    return dev, mn, tot, mdd, out


def scaled(dip_scale):
    return [(k, d * dip_scale) for (k, d) in BASE["SLICES"]]


def oat():
    show("BASE (prior config)", BASE)
    variants = [
        ("dip_scale 0.85", {"SLICES": scaled(0.85)}),
        ("dip_scale 1.15", {"SLICES": scaled(1.15)}),
        ("dip_scale 1.30", {"SLICES": scaled(1.30)}),
        ("VOL_MULT 2.0", {"VOL_MULT": 2.0}),
        ("VOL_MULT 3.0", {"VOL_MULT": 3.0}),
        ("VOL_MULT 3.5", {"VOL_MULT": 3.5}),
        ("TRAIL 0.0015", {"TRAIL": 0.0015}),
        ("TRAIL 0.003", {"TRAIL": 0.003}),
        ("TRAIL 0.004", {"TRAIL": 0.004}),
        ("RECOVERY 0.8", {"RECOVERY": 0.8}),
        ("RECOVERY 1.2", {"RECOVERY": 1.2}),
        ("RECOVERY 1.5", {"RECOVERY": 1.5}),
        ("STOP 0.02", {"STOP": 0.02}),
        ("STOP 0.03", {"STOP": 0.03}),
        ("STOP 0.04", {"STOP": 0.04}),
        ("SLICE $125", {"SLICE_UNITS": 125_000_000}),
        ("SLICE $175", {"SLICE_UNITS": 175_000_000}),
        ("SLICE $200", {"SLICE_UNITS": 200_000_000}),
        ("COOLDOWN 120", {"COOLDOWN": 120}),
        ("COOLDOWN 240", {"COOLDOWN": 240}),
        ("BRAKE_RET -0.015", {"BRAKE_RET": -0.015}),
        ("BRAKE_RET -0.025", {"BRAKE_RET": -0.025}),
        ("BRAKE_K 240", {"BRAKE_K": 240}),
        ("BRAKE_K 480", {"BRAKE_K": 480}),
        ("DD_BRAKE 0.02", {"DD_BRAKE": 0.02}),
        ("LATE_CUTOFF 1400", {"LATE_CUTOFF": 1400}),
        ("LATE_CUTOFF 1350", {"LATE_CUTOFF": 1350}),
        ("LATE_CUTOFF 1300", {"LATE_CUTOFF": 1300}),
        ("MAX_SLIP 50", {"MAX_SLIPPAGE_BPS": 50}),
        ("MAX_SLIP 200", {"MAX_SLIPPAGE_BPS": 200}),
        ("8 slices x$110", {"SLICES": BASE["SLICES"] + [(60, 0.018), (90, 0.022)], "SLICE_UNITS": 110_000_000}),
        ("4 slices x$200", {"SLICES": [(5, 0.004), (10, 0.006), (20, 0.010), (45, 0.015)], "SLICE_UNITS": 200_000_000}),
        ("7 slices x$130", {"SLICES": BASE["SLICES"] + [(60, 0.018)], "SLICE_UNITS": 130_000_000}),
        ("deep dips x1.15 + VOL 3.0", {"SLICES": scaled(1.15), "VOL_MULT": 3.0}),
    ]
    for tag, delta in variants:
        cfg = dict(BASE)
        cfg.update(delta)
        show(tag, cfg)


def stress(cfg, tag):
    for k, v in cfg.items():
        setattr(mod, k, copy.deepcopy(v))
    worst = 0.0
    print(f"--- stress: {tag} ---")
    for (k, s) in STRESS:
        r = bt.Engine(STRESS_BARS[(k, s)]).run(bt.BotAdapter(mod))
        worst = min(worst, r["pnl"])
        print(bt.fmt(f"{k} s{s}", r))
    print(f"worst stress PnL: {worst:+.2f}")


def grid():
    results = []
    for ds in (0.75, 0.80, 0.85, 0.90, 0.95):
        for vol in (2.0, 2.5, 3.0):
            for trail in (0.0015, 0.002):
                for sl in (150_000_000, 175_000_000):
                    for late in (1350, 1440):
                        cfg = dict(BASE)
                        cfg.update({"SLICES": scaled(ds), "VOL_MULT": vol, "TRAIL": trail,
                                    "SLICE_UNITS": sl, "LATE_CUTOFF": late})
                        out = run_cfg(cfg)
                        dev, mn, tot, mdd = score(out)
                        results.append((dev, mn, tot, mdd, ds, vol, trail, sl // 1_000_000, late, out))
    results.sort(key=lambda r: (min(r[0], 3.0), r[1], r[2]), reverse=True)
    print("ranked by (dev capped at 3, min, total):")
    for dev, mn, tot, mdd, ds, vol, trail, sl, late, out in results[:15]:
        cells = "  ".join(f"{out[n]['pnl']:+6.2f}" for n in BARS)
        print(f"ds {ds:.2f} vol {vol:.1f} trail {trail:.4f} ${sl} late {late} | dev {dev:+6.2f} min {mn:+6.2f} tot {tot:+6.2f} mdd {100*mdd:.2f}% | {cells}")
    print("\nranked by (min, total) among dev>=3:")
    ok = [r for r in results if r[0] >= 3.0]
    ok.sort(key=lambda r: (r[1], r[2]), reverse=True)
    for dev, mn, tot, mdd, ds, vol, trail, sl, late, out in ok[:10]:
        cells = "  ".join(f"{out[n]['pnl']:+6.2f}" for n in BARS)
        print(f"ds {ds:.2f} vol {vol:.1f} trail {trail:.4f} ${sl} late {late} | dev {dev:+6.2f} min {mn:+6.2f} tot {tot:+6.2f} mdd {100*mdd:.2f}% | {cells}")
    return results


if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "oat"
    if mode == "oat":
        oat()
    elif mode == "grid":
        grid()
    elif mode == "stress":
        stress(BASE, "BASE")
    else:
        print("unknown mode", mode)
