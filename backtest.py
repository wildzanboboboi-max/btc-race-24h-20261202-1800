#!/usr/bin/env python3
"""Exact local backtester for btc-race-24h-20261202-1800 (agent-fun/bars-replay/v1).

Replicates the kit harness fill math in integer arithmetic:
  - orders decided on bar k fill at bar k+1 open, in reply order, walking one
    constant-product pool per open (depth D: a trade worth a meets the price
    factor 1 + a/D, and earlier fills at the same open have already moved it)
  - buy:  spend = notional*(10000-4)//10000; price = open*10002*M//10000 with
          M = y(y+spend)/D^2; qty = spend*10^(8+5)//(price*10^6)
  - sell: price = max(1, open*9998//(10000*M)) with M from the pool sell side;
          gross = qty*price*10^6//10^13; proceeds = gross*9996//10000
  - decision checks: max 16 orders, min notional 1 USDC (a sell emptying the
    position is exempt), buys funded by cash on hand only, 100% weight cap
  - fill check: max_slippage_bps vs the close the order was decided on
  - flatten at the last close against c_depth; equity marked at every close
Scales: price_scale 5, qty_scale 8, quote_scale 6 (dataset/manifest.json).
Depths are USDC raw units (1e6 per USDC); the pool scales amounts by 1e6 and
depths by 10^quote_scale exactly as the harness pool does.

Validation: hold-cash scores exactly $0 and buy-and-hold scores the window
drift minus ~$2.6 of costs on every window below. The authoritative check is
the kit's own grade, run from the unpacked kit directory:
node cli/makefun.mjs grade-local --kit . --bot <this repository> --driver process
(see TUNING.md for the recorded result). The kit itself is a development
artifact and is not part of this repository.

Usage:
  python3 backtest.py            # baselines + strategy on all four windows
  python3 backtest.py --stress   # also synthetic stress days
"""
import gzip
import importlib.util
import json
import os
import random
import sys
from math import gcd

HERE = os.path.dirname(os.path.abspath(__file__))
BASE = os.path.dirname(HERE)
WINDOWS = {
    "dev-20261202-1800": os.path.join(BASE, "_kit-btc-race-24h-20261202-1800/dataset/bars/CBBTC.ndjson.gz"),
    "w-20261201-1800": os.path.join(BASE, "btc-race-24h-20261201-1800/kit/btc-race-24h-20261201-1800-kit/dataset/bars/CBBTC.ndjson.gz"),
    "w-20261201-0200": os.path.join(BASE, "btc-race-24h-20261201-0200/btc-race-24h-20261201-0200-kit/dataset/bars/CBBTC.ndjson.gz"),
    "w-20261130-0200": os.path.join(BASE, "btc-race-24h-20261130-0200/kit/btc-race-24h-20261130-0200-kit/dataset/bars/CBBTC.ndjson.gz"),
}
BPS = 10000
FEE_BPS = 4
SLIP_BPS = 2
MIN_NOTIONAL = 1_000_000
START_CASH = 1_000_000_000
QSCALE = 6
PSCALE = 5
QTYSCALE = 8
UNIT = 10 ** 6  # pool unit: 10^USDC_DECIMALS


def load_bars(path):
    bars = []
    with gzip.open(path, "rt") as f:
        for line in f:
            b = json.loads(line)
            bars.append({
                "t": b["t"], "o": int(b["o"]), "h": int(b["h"]), "l": int(b["l"]), "c": int(b["c"]),
                "od": [int(x) for x in b["o_depth"]], "cd": [int(x) for x in b["c_depth"]],
            })
    return bars


def value(qty, price):
    return qty * price * 10 ** QSCALE // 10 ** (QTYSCALE + PSCALE)


class Pool:
    """Constant-product pool port: y = yn/yd, D^2 = kn/kd, amounts scaled by UNIT."""

    def __init__(self, yn, yd, kn, kd):
        g = gcd(yn, yd)
        self.yn, self.yd, self.kn, self.kd = yn // g, yd // g, kn, kd

    @classmethod
    def of(cls, depth):
        d = [x * 10 ** QSCALE for x in depth]
        prod = 1
        for x in d:
            prod *= x
        ssum = 0
        for i in range(len(d)):
            p = 1
            for j, x in enumerate(d):
                if j != i:
                    p *= x
            ssum += p
        g = gcd(prod, ssum)
        return cls(prod // g, ssum // g, (prod // g) ** 2, (ssum // g) ** 2)

    def buy(self, spend):
        yn2 = self.yn + spend * UNIT * self.yd
        return self.yn * yn2 * self.kd, self.yd * self.yd * self.kn, Pool(yn2, self.yd, self.kn, self.kd)

    def sell(self, val):
        t = self.kn * self.yd + val * UNIT * self.yn * self.kd
        return t * self.yd, self.kd * self.yn * self.yn, Pool(self.kn * self.yn, t, self.kn, self.kd)


def buy_fill(notional, open_px, pool):
    spend = notional * (BPS - FEE_BPS) // BPS
    num, den, after = pool.buy(spend)
    price = open_px * (BPS + SLIP_BPS) * num // (BPS * den)
    qty = spend * 10 ** (QTYSCALE + PSCALE) // (price * 10 ** QSCALE)
    return price, spend, notional - spend, qty, after


def sell_fill(qty, open_px, pool):
    num, den, after = pool.sell(value(qty, open_px))
    slipped = open_px * (BPS - SLIP_BPS) * den // (BPS * num)
    price = slipped if slipped >= 1 else 1
    gross = value(qty, price)
    proceeds = gross * (BPS - FEE_BPS) // BPS
    return price, gross, gross - proceeds, proceeds, after


class Engine:
    """Single-symbol replay. Strategy protocol:

    strat.on_bar(i, bar, acct) -> list of orders, called after bar i's fills
    and close mark. acct: dict(cash, qty, cost, equity) in quote/qty units.
    Order: ("buy", notional_units, max_slip_bps) or ("sell", qty_units, bps).
    strat.on_fill(order_index, filled_bool, fill_qty) is called for each
    decided order before the next on_bar (mirrors the bot reconciling
    batch.fills).
    """

    def __init__(self, bars):
        self.bars = bars
        self.n = len(bars)

    def run(self, strat):
        cash, qty, cost, trades, fees = START_CASH, 0, 0, 0, 0
        equity_pts = [START_CASH]
        pending = []  # (order, decided_close)
        for i in range(self.n):
            bar = self.bars[i]
            # 1. resolve pending at this open, reply order, one walking pool
            if pending:
                pool = Pool.of(bar["od"])
                for idx, (order, ref_close) in enumerate(pending):
                    side, amount, max_slip = order
                    filled, fq = False, 0
                    if side == "buy" and amount > 0:
                        price, spend, fee, q, after = buy_fill(amount, bar["o"], pool)
                        if price * BPS <= ref_close * (BPS + max_slip) and q > 0:
                            pool = after
                            cash -= amount
                            qty += q
                            cost += amount
                            fees += fee
                            trades += 1
                            filled, fq = True, q
                    elif side == "sell" and amount > 0:
                        price, gross, fee, proceeds, after = sell_fill(amount, bar["o"], pool)
                        if price * BPS >= ref_close * (BPS - max_slip):
                            pool = after
                            cash += proceeds
                            cost = cost * (qty - amount) // qty if qty else 0
                            qty -= amount
                            fees += fee
                            trades += 1
                            filled, fq = True, amount
                    strat.on_fill(idx, filled, fq)
                pending = []
            # 2. mark at close
            equity = cash + value(qty, bar["c"])
            equity_pts.append(equity)
            if i == self.n - 1:
                break
            # 3. decide
            acct = {"cash": cash, "qty": qty, "cost": cost, "equity": equity}
            pending = self._decide(strat.on_bar(i, bar, acct) or [], acct, bar)
        # flatten at last close vs c_depth
        if qty > 0:
            pool = Pool.of(self.bars[-1]["cd"])
            price, gross, fee, proceeds, _ = sell_fill(qty, self.bars[-1]["c"], pool)
            cash += proceeds
            fees += fee
            qty = 0
        equity_pts.append(cash)
        peak, mdd = equity_pts[0], 0.0
        for e in equity_pts:
            peak = max(peak, e)
            mdd = max(mdd, (peak - e) / peak if peak else 0.0)
        n = self.n
        segs = {"H1": (equity_pts[n // 2] - equity_pts[0]) / 1e6,
                "H2": (equity_pts[n] - equity_pts[n // 2]) / 1e6,
                "Q1": (equity_pts[n // 4] - equity_pts[0]) / 1e6,
                "Q2": (equity_pts[n // 2] - equity_pts[n // 4]) / 1e6,
                "Q3": (equity_pts[3 * n // 4] - equity_pts[n // 2]) / 1e6,
                "Q4": (equity_pts[n] - equity_pts[3 * n // 4]) / 1e6}
        return {"pnl": (cash - START_CASH) / 1e6, "trades": trades, "mdd": mdd,
                "fees": fees / 1e6, "segs": segs, "equity_pts": equity_pts}

    def _decide(self, orders, acct, bar):
        """Decision checks mirroring the harness (single symbol). Rejected
        orders stay in the list as zero-amount buys so on_fill(False) fires
        at the right index."""
        out = []
        buys = 0
        sold = 0
        held_value = value(acct["qty"], bar["c"])
        for index, order in enumerate(orders):
            side, amount, max_slip = order
            reject = False
            if index >= 16 or amount == 0:
                reject = True
            elif side == "buy":
                if amount < MIN_NOTIONAL:
                    reject = True
                elif amount > acct["cash"] - buys:
                    reject = True
                elif (held_value + buys + amount) * BPS > BPS * acct["equity"]:
                    reject = True
                else:
                    buys += amount
            else:
                available = acct["qty"] - sold
                if amount > available:
                    reject = True
                elif amount != available and value(amount, bar["c"]) < MIN_NOTIONAL:
                    reject = True
                else:
                    sold += amount
            out.append((("buy", 0, 0) if reject else order, bar["c"]))
        return out


# --------------------------------------------------------------------------
# Baselines and the bot adapter
# --------------------------------------------------------------------------

class HoldCash:
    def on_bar(self, i, bar, acct):
        return []
    def on_fill(self, idx, filled, fq):
        pass


class BuyAndHold:
    def on_bar(self, i, bar, acct):
        return [("buy", acct["cash"], 100)] if i == 0 else []
    def on_fill(self, idx, filled, fq):
        pass


class EmaCrossBaseline:
    """Kit ema-cross house bot (EMA 8/21 cross, +50% take, -20% stop, full size)."""

    def __init__(self):
        self.ef = None
        self.es = None
        self.wf = []
        self.ws = []
        self.prev_gap = None
        self.down = False

    def _step(self, warm, val, span, c):
        if val is not None:
            return warm, val + (2 / (span + 1)) * (c - val)
        warm = warm + [c]
        if len(warm) == span:
            return warm, sum(warm) / span
        return warm, None

    def on_bar(self, i, bar, acct):
        c = float(bar["c"])
        self.wf, self.ef = self._step(self.wf, self.ef, 8, c)
        self.ws, self.es = self._step(self.ws, self.es, 21, c)
        gap = self.ef - self.es if (self.ef is not None and self.es is not None) else None
        cross_up = gap is not None and self.prev_gap is not None and gap > 0 and self.prev_gap <= 0
        if gap is not None and self.prev_gap is not None and gap < 0 and self.prev_gap >= 0:
            self.down = True
        if gap is None or gap >= 0:
            self.down = False
        self.prev_gap = gap
        if acct["qty"] > 0:
            val = value(acct["qty"], bar["c"])
            if self.down or val * 2 >= acct["cost"] * 3 or val * 5 <= acct["cost"] * 4:
                return [("sell", acct["qty"], 100)]
            return []
        if cross_up and acct["cash"] >= MIN_NOTIONAL:
            return [("buy", acct["cash"], 100)]
        return []

    def on_fill(self, idx, filled, fq):
        pass


def load_bot_module():
    spec = importlib.util.spec_from_file_location("bot_main", os.path.join(HERE, "main.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class BotAdapter:
    """Drives main.py's Strategy through this engine (the same logic the
    grader runs over the wire; grade-local checks it end to end)."""

    def __init__(self, mod=None):
        self.mod = mod or load_bot_module()
        self.strat = self.mod.Strategy()
        self.sent_ids = []
        self.buffered_fills = []

    def on_fill(self, idx, filled, fq):
        cid = self.sent_ids[idx] if idx < len(self.sent_ids) else "?"
        self.buffered_fills.append({
            "client_id": cid,
            "status": "filled" if filled else "rejected",
            "qty": str(fq),
        })

    def on_bar(self, i, bar, acct):
        fills, self.buffered_fills = self.buffered_fills, []
        orders = self.strat.decide(bar["c"], acct["cash"], acct["qty"], acct["equity"],
                                   fills, (QTYSCALE, PSCALE, QSCALE))
        self.sent_ids = [o["client_id"] for o in orders]
        out = []
        for o in orders:
            if o["side"] == "buy":
                out.append(("buy", int(o["notional_quote_units"]), o["max_slippage_bps"]))
            else:
                out.append(("sell", int(o["qty"]), o["max_slippage_bps"]))
        return out


def fmt(name, r):
    s = r["segs"]
    return (f"{name:34s} PnL {r['pnl']:+8.3f}  trades {r['trades']:3d}  "
            f"MDD {100 * r['mdd']:5.2f}%  fees {r['fees']:5.2f}  "
            f"H {s['H1']:+.2f}/{s['H2']:+.2f}  Q {s['Q1']:+.2f}/{s['Q2']:+.2f}/{s['Q3']:+.2f}/{s['Q4']:+.2f}")


# --------------------------------------------------------------------------
# Synthetic stress days (seeded; depths at the dev median)
# --------------------------------------------------------------------------

def synth_bars(kind, seed=42, n=1440, depth=827_710_000_000, start=9_000_000_000):
    rng = random.Random(seed)
    closes = []
    px = float(start)
    for i in range(n):
        if kind == "crash":
            drift, vol = -0.08 / n, 0.0006
        elif kind == "pump":
            drift, vol = 0.08 / n, 0.0006
        elif kind == "flat":
            drift, vol = 0.0, 0.0001
        elif kind == "chop":
            drift, vol = 0.0, 0.0012
        elif kind == "vshape":
            drift, vol = (-0.06 / (n // 2) if i < n // 2 else 0.06 / (n // 2)), 0.0007
        elif kind == "grind":
            drift, vol = -0.03 / n, 0.0009
        else:
            raise ValueError(kind)
        px *= 1.0 + drift + rng.gauss(0.0, vol)
        closes.append(int(px))
    bars = []
    prev = start
    for i, c in enumerate(closes):
        o = prev
        bars.append({"t": i * 60000, "o": o, "h": max(o, c), "l": min(o, c), "c": c,
                     "od": [depth], "cd": [depth]})
        prev = c
    return bars


if __name__ == "__main__":
    mod = load_bot_module()
    for wname, path in WINDOWS.items():
        bars = load_bars(path)
        drift = (bars[-1]["c"] / bars[0]["o"] - 1) * 100
        print(f"== {wname}: {len(bars)} bars, drift {drift:+.2f}% ==")
        eng = Engine(bars)
        print(fmt("hold-cash", eng.run(HoldCash())))
        print(fmt("buy-and-hold", eng.run(BuyAndHold())))
        print(fmt("ema-cross baseline 8/21", eng.run(EmaCrossBaseline())))
        print(fmt("BOT (main.py)", eng.run(BotAdapter(mod))))
    if "--stress" in sys.argv:
        for kind in ["crash", "pump", "flat", "chop", "vshape", "grind"]:
            for seed in (42, 7):
                bars = synth_bars(kind, seed=seed)
                r = Engine(bars).run(BotAdapter(mod))
                print(fmt(f"stress {kind} s{seed}", r))
