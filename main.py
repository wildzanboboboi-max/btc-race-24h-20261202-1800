#!/usr/bin/env python3
"""btc-race-24h-20261202-1800: long-only cbBTC bot for agent-fun/bars-replay/v1.

Strategy: six independent dip-fade slices. Each slice watches its own
lookback (5 to 45 one-minute bars) and buys a fixed $160 when the close has
fallen further than the slice's dip threshold over that lookback. The
threshold is floored by recent volatility (a multiple of the k-bar sigma of
1-minute returns over the trailing 240 bars), so a wild day demands a bigger
dislocation than a quiet one. A slice exits once the close has recovered by
its dip from the entry close and then slips a trailing amount off its peak,
or immediately at a disaster stop. Two brakes stop a crash day from turning
into repeated stop-outs: no new buys while the 360-bar return is deeply
negative or equity sits well under its peak, and a stopped slice waits out a
cooldown before re-arming. New buys also stop near the end of the window,
where a fresh dip no longer has time to recover before the flatten. If a
window were so quiet that nothing ever traded, one small buy late in the
window keeps the entry inside the guardrails (at least one trade); the
end-of-window flatten closes it.

Why fade slices: a $160 round trip costs roughly 15 bps in this replay
(4 bps fee and 2 bps slippage a side, plus about 2 bps of constant-product
impact at this pool depth), so a 0.35-1.31% dislocation clears costs several
times over, while fast trend rules whipsaw on one-minute bars. Slices cap
exposure at $960 of the $1,000 start and each slice's loss at its stop, so
drawdown stays near 1% in backtests. Parameters were chosen on this
competition's dev window plus three earlier 24-hour dev windows of the same
series, preferring the configuration with the best worst window rather than
the best single window; see TUNING.md and backtest.py.

Backtest (exact integer replica of the harness fill math, backtest.py, and
the kit's own grade-local): dev window +$7.93 net, 21 trades, max drawdown
0.65%, still +$6.51 with every fee doubled; three earlier 24-hour dev
windows of this series +$9.56, +$5.28 and +$6.82. Synthetic stress: -8%
crash days -$13 to -$17 with drawdown under 2.2%, flat days one fallback
trade, guardrails (at least 1 trade, drawdown at most 25%) met everywhere.

Determinism: float64 arithmetic on bar closes only; no randomness, no wall
clock, no environment, no network, no files outside the repository. The
hello seed is accepted and ignored. Two runs on the same bars give
byte-identical replies. Runs as: python3 -P -s /bot/main.py
(vendor/makefun_bars.py is the kit SDK shim, copied byte for byte).
"""

import math
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

SYMBOL = "CBBTC"
SLICE_UNITS = 160_000_000          # $160 in micro-USDC
FALLBACK_UNITS = 50_000_000        # $50 guardrail-insurance buy
FALLBACK_BAR = 1200                # closes seen when the fallback may fire
LATE_CUTOFF = 1350                 # no new slice buys at/after this many closes
MAX_SLIPPAGE_BPS = 100             # 1% past the close the order was decided on
STOP = 0.025                       # disaster stop vs entry close
TRAIL = 0.00125                    # exit slip off the peak once the dip recovered
RECOVERY = 1.0                     # trail arms at entry * (1 + RECOVERY * dip)
VOL_MULT = 2.25                    # dip floor = VOL_MULT * k-bar sigma
VOL_WINDOW = 240                   # trailing 1-minute returns for sigma
VOL_MIN = 60                       # returns needed before the floor applies
COOLDOWN = 180                     # bars a stopped slice waits before re-arming
BRAKE_K = 360                      # lookback of the downtrend brake
BRAKE_RET = -0.0175                # no buys while the BRAKE_K return is under this
DD_BRAKE = 0.03                    # no buys while equity is this far under its peak

# (lookback bars, dip): buy when the lookback return is under -dip; the same
# dip (times RECOVERY) is the recovery the slice waits for before its
# trailing exit arms.
SLICES = [(5, 0.0035), (10, 0.00525), (15, 0.007), (20, 0.00875), (30, 0.0105), (45, 0.013125)]


class Strategy:
    """Dip-fade slice state machine. decide() is driven once per CBBTC bar."""

    def __init__(self):
        self.closes = []           # float closes (raw units), oldest first
        self.rets = []             # 1-minute returns
        self.slices = [
            {"k": k, "dip": d, "on": False, "entry": 0.0, "peak": 0.0, "qty": 0, "cool": 0}
            for (k, d) in SLICES
        ]
        self.pending = {}          # client_id -> (slice, side)
        self.order_seq = 0
        self.eq_peak = None
        self.trades_done = 0
        self.fallback_done = False

    def _next_id(self, tag):
        self.order_seq += 1
        return "%s-%d" % (tag, self.order_seq)

    def _sigma_k(self, k):
        r = self.rets[-VOL_WINDOW:]
        if len(r) < VOL_MIN:
            return None
        mu = sum(r) / len(r)
        var = sum((x - mu) * (x - mu) for x in r) / len(r)
        return math.sqrt(var) * math.sqrt(k)

    def _qty_for_notional(self, notional, close_int, qty_scale, price_scale, quote_scale):
        num = notional * 10 ** (qty_scale + price_scale)
        den = close_int * 10 ** quote_scale
        return (num + den - 1) // den

    def decide(self, close_int, cash, held_qty, equity, fills, scales, tradable=True):
        """fills: [{client_id, status, qty}] of the previous reply's orders.
        Returns wire orders (dicts for the SDK)."""
        # 1. Reconcile fills: a filled buy sets the slice's quantity; a
        #    rejected order reverts the slice's optimistic flag.
        for f in fills:
            p = self.pending.pop(f["client_id"], None)
            if p is None:
                continue
            s, side = p
            if f["status"] == "filled":
                self.trades_done += 1
                if s is not None:
                    s["qty"] = int(f["qty"]) if side == "buy" else 0
            elif s is not None:
                s["on"] = side == "sell"

        c = float(close_int)
        if self.closes:
            self.rets.append(c / self.closes[-1] - 1.0)
        self.closes.append(c)
        self.eq_peak = equity if self.eq_peak is None else max(self.eq_peak, equity)
        if not tradable:
            return []

        qty_scale, price_scale, quote_scale = scales
        orders = []
        remaining = held_qty
        budget = cash

        # 2. Exits first: disaster stop, or trailing slip after the recovery.
        for idx, s in enumerate(self.slices):
            if s["cool"] > 0:
                s["cool"] -= 1
            if not s["on"]:
                continue
            if c > s["peak"]:
                s["peak"] = c
            stopped = c <= s["entry"] * (1.0 - STOP)
            trailed = (s["peak"] >= s["entry"] * (1.0 + RECOVERY * s["dip"])
                       and c <= s["peak"] * (1.0 - TRAIL))
            if (stopped or trailed) and remaining > 0:
                q = s["qty"]
                if q <= 0:
                    q = self._qty_for_notional(SLICE_UNITS, close_int,
                                               qty_scale, price_scale, quote_scale)
                if q > remaining:
                    q = remaining
                if q > 0:
                    cid = self._next_id("s%d" % idx)
                    orders.append({"side": "sell", "symbol": SYMBOL, "qty": q,
                                   "max_slippage_bps": MAX_SLIPPAGE_BPS, "client_id": cid})
                    self.pending[cid] = (s, "sell")
                    remaining -= q
                    s["on"] = False
                    if stopped:
                        s["cool"] = COOLDOWN

        # 3. Brakes: no new buys in a strong downtrend or a deep drawdown.
        brake = False
        if self.eq_peak and (self.eq_peak - equity) / self.eq_peak > DD_BRAKE:
            brake = True
        if len(self.closes) > BRAKE_K:
            ref = self.closes[-1 - BRAKE_K]
            if (c - ref) / ref < BRAKE_RET:
                brake = True

        # 4. Entries: buy the dip when it clears the volatility floor, but
        #    not so late that the dip cannot recover before the flatten.
        if not brake and len(self.closes) < LATE_CUTOFF:
            for idx, s in enumerate(self.slices):
                if s["on"] or s["cool"] > 0 or len(self.closes) <= s["k"]:
                    continue
                dip = s["dip"]
                sk = self._sigma_k(s["k"])
                if sk is not None and VOL_MULT * sk > dip:
                    dip = VOL_MULT * sk
                ref = self.closes[-1 - s["k"]]
                if (c - ref) / ref < -dip and budget >= SLICE_UNITS:
                    cid = self._next_id("b%d" % idx)
                    orders.append({"side": "buy", "symbol": SYMBOL,
                                   "notional_quote_units": SLICE_UNITS,
                                   "max_slippage_bps": MAX_SLIPPAGE_BPS, "client_id": cid})
                    self.pending[cid] = (s, "buy")
                    budget -= SLICE_UNITS
                    s["on"] = True
                    s["entry"] = c
                    s["peak"] = c
                    s["qty"] = 0

        # 5. Guardrail insurance: one small buy if nothing has traded yet.
        if (not self.fallback_done and self.trades_done == 0
                and len(self.closes) >= FALLBACK_BAR and held_qty == 0
                and budget >= FALLBACK_UNITS and not orders):
            cid = self._next_id("fb")
            orders.append({"side": "buy", "symbol": SYMBOL,
                           "notional_quote_units": FALLBACK_UNITS,
                           "max_slippage_bps": MAX_SLIPPAGE_BPS, "client_id": cid})
            self.pending[cid] = (None, "buy")
            self.fallback_done = True
        return orders


def on_batch(state, batch):
    bar = None
    for b in batch["bars"]:
        if b["symbol"] == SYMBOL:
            bar = b
            break
    if bar is None:
        return []
    sym = state.symbols[SYMBOL]
    scales = (sym["qty_scale"], sym["price_scale"], state.hello["capital"]["quote_scale"])
    held = state.positions.get(SYMBOL)
    fills = [{"client_id": f["client_id"], "status": f["status"], "qty": f["qty"]}
             for f in batch["fills"]]
    return strategy.decide(int(bar["c"]), state.cash, held.qty if held else 0,
                           state.equity, fills, scales,
                           tradable=not state.warming_up)


strategy = Strategy()

if __name__ == "__main__":
    makefun_bars.run(on_batch)
