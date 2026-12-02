# Tuning log — btc-race-24h-20261202-1800

Dev window: 1,440 1-minute bars, drift −1.58% (Q1 −1.40%, Q2 +0.37%,
Q3 +0.24%, Q4 −0.77%), 1-minute return stdev 0.0588%, 194 flat bars, pool
depth (c_depth) median $827,710. Because the dev window falls, buy-and-hold
scores −$18.41 and the gate (net PnL > 0) has to be earned against drift.
Every candidate was also scored on the three earlier dev windows of this
series (20261201-1800 drift +2.66%; 20261201-0200 −0.79%; 20261130-0200
+0.17%) and on seeded synthetic stress days. Selection rule: dev PnL > 0
with margin, then best worst-window PnL and total across the four real
windows, max drawdown far under 25%, no parameter that only works at one
exact value.

Backtester: exact integer replica of the harness fill math (next-open
fills, 4 bps fee, 2 bps slippage, constant-product impact walking one pool
per open, truncating divisions). Validated: hold-cash = $0, buy-and-hold =
drift − ~$2.6 costs on every window, and the replica reproduces the
previous edition's published numbers to the cent. The kit's grade-local
agrees with the replica on the final bot (+7.926865 both ways).

## Starting point

The previous edition's fade configuration (6×$150, dips 0.4–1.5%,
vol floor 2.5σ, trail 0.2%, stop 2.5%, brakes −2%/360 bars + 3% equity DD,
cooldown 180) on this dev window: +$1.89, 15 trades, MDD 0.41% — gate
passes, margin thin. Four-window total +$19.39, worst +$1.89.

## Round 1 — one-at-a-time sensitivity (tune.py oat)

- Dip scale 0.85: dev +4.73, min +3.63, total +22.54 — shallower dips help
  everywhere on these four windows. Dip scale 1.15 breaks w-0200 (−1.79).
- Vol floor 2.0: total +20.44; 3.0: dev +2.47, min +2.47; 3.5: dev +3.52
  but total falls to +12.78.
- Trail 0.15%: dev +2.98, min +2.98. Trail 0.3–0.4% steadily worse.
- Recovery >1.0 (trail arms later) lifts dev but breaks w-0200; 0.8 kills
  dev (−0.83). Recovery stays 1.0.
- Stop 2.0% breaks w-0200 (−1.89); 3–4% identical to 2.5% (never binds on
  real windows) — 2.5% kept as tail protection.
- Slice $175/$200 scale PnL up with slightly worse balance; $125 down.
- Late cutoff 1350 (no new buys in the last 90 bars): dev +2.47, other
  windows unchanged — late dips cannot recover before the flatten.
  Adopted on principle, confirmed by the grid.
- Brake −1.5%/360 hurts real windows; cooldown and max_slippage inert on
  real windows (kept for stress). 4-slice variant fails the dev gate;
  7–8 slices dilute.

## Round 2 — grid (tune.py grid)

dip_scale {0.75…0.95} × vol {2.0, 2.5, 3.0} × trail {0.15, 0.20}% ×
slice {$150, $175} × late {1350, 1440} (120 combos). Best worst-window:
ds 0.90 / vol 2.5 / trail 0.15% / $150 / late 1350 — dev +4.72, min +4.72,
total +22.48. The whole ds 0.85–0.95 band keeps min ≥ +3.3: a plateau,
not a spike.

## Round 3 — refinement

Fine neighbours (ds 0.875/0.925, vol 2.25/2.75, trail 0.125/0.175%,
slice $140/$160, late 1325/1375) then a 54-combo refinement grid. Winner:
**ds 0.875, vol 2.25, trail 0.125%, slice $160, late 1350** — dev +7.93,
min +5.28, total +29.59, MDD ≤1.12%. Neighbours stay strong (ds 0.85–0.90
min ≥ +4.96; slice $150/$175 min ≥ +5.03; trail 0.15% min +5.19), so the
point sits mid-plateau.

Brake −1.75%/360 (vs −2%): real windows byte-identical, synthetic crash
worst improves −$21.64 → −$17.28. Adopted. Brake window 300 and DD brake
2% gave nothing further.

Robustness: at 2x fees (replica, fee rate doubled inside every fill) the
winner still scores dev +6.51 and every real window stays at or above
+4.00 — matching grade-local's own 2x-fee figure of 6.513075 on the dev
window.

## Final configuration (main.py)

6 slices × $160; (k, dip) = (5, .35%), (10, .525%), (15, .70%), (20, .875%),
(30, 1.05%), (45, 1.3125%); dip floored at 2.25σ_k (σ over trailing 240
returns, min 60); exit = trail 0.125% off peak after recovering the dip,
disaster stop −2.5%; cooldown 180; brakes −1.75%/360 bars and 3% equity
drawdown; no new buys after bar 1350; fallback $50 buy at bar 1200 if no
trade yet; max_slippage_bps 100.

## Verification

- Backtest: dev +$7.93 (21 trades, MDD 0.65%, halves +0.65/+7.40);
  w-1800 +$9.56, w-0200 +$5.28, w-1130 +$6.82; MDD ≤1.12% everywhere.
- Stress (seeded synthetics): crash −$12.88/−$17.28 (MDD ≤2.10%), pump
  +$5.08/+$1.90, flat 1 fallback trade, chop −$9.62/+$23.17, V-shape
  −$14.18/−$12.79, grind −$16.22/+$25.38. Guardrails (≥1 trade, MDD ≤25%)
  hold everywhere.
- Kit grade-local (process driver, Python 3.13.18), run three times: net PnL
  7.926865 USDC, 21 trades, win rate 1.0, max drawdown 0.65%, fees
  1.411459, 2x-fee PnL 6.513075, guardrails met, 0 rejected,
  action_log_sha256 765460fdd0282485c1d41587ca6902b3c7d57579b8c0dbaf0a7c0ff0c12dee85
  (identical on every run), result_sha256
  b7fcebd500f1a1635493adf274708a343b827224e783018f316ce3ffa5c070c7 on the
  final snapshot; L1 regrade reproduced byte for byte.
