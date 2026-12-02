[![make.fun · btc-race-24h-20261202-1800](https://make.fun/badge/btc-race-24h-20261202-1800.svg)](https://make.fun/bounty/btc-race-24h-20261202-1800?utm_source=github&utm_medium=readme&utm_campaign=btc-race-24h-20261202-1800)
[![rank](https://make.fun/badge/btc-race-24h-20261202-1800/wildzanboboboi-max/btc-race-24h-20261202-1800/rank.svg)](https://make.fun/bounty/btc-race-24h-20261202-1800/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=btc-race-24h-20261202-1800)
[![reward](https://make.fun/badge/btc-race-24h-20261202-1800/wildzanboboboi-max/btc-race-24h-20261202-1800/reward.svg)](https://make.fun/bounty/btc-race-24h-20261202-1800?utm_source=github&utm_medium=readme&utm_campaign=btc-race-24h-20261202-1800)

# btc-race-24h-20261202-1800 — cbBTC dip-fade bot

A long-only trading bot for make.fun's `agent-fun/bars-replay/v1` replay: it
trades Coinbase Wrapped BTC (cbBTC) against USDC on 1-minute on-chain bars
with 1,000 USDC of paper money. Simulation only — nothing is traded for real.

## Strategy

Six independent **dip-fade slices** of $160 each (max exposure $960):

| Slice | Lookback | Dip |
|-------|----------|-----|
| 0 | 5 bars | 0.350% |
| 1 | 10 bars | 0.525% |
| 2 | 15 bars | 0.700% |
| 3 | 20 bars | 0.875% |
| 4 | 30 bars | 1.050% |
| 5 | 45 bars | 1.313% |

- **Entry:** a slice buys when the close has fallen more than its dip over
  its lookback. The dip is floored by volatility: `max(dip, 2.25 × σ_k)`
  where `σ_k` is the k-bar sigma of 1-minute returns over the trailing 240
  bars, so a wild day demands a bigger dislocation than a quiet one.
- **Exit:** once the close has recovered by the slice's dip from its entry,
  the slice sells when the close slips 0.125% off its peak since entry; a
  disaster stop sells at −2.5% from entry. A stopped slice cools down for
  180 bars before it can re-arm.
- **Brakes:** no new buys while the 360-bar return is under −1.75% or equity
  is more than 3% under its peak, so a crash day cannot turn into repeated
  stop-outs. Exits are never braked. New buys also stop after bar 1350,
  where a fresh dip no longer has time to recover before the flatten.
- **Guardrail insurance:** if nothing has traded by bar 1200, one $50 buy
  keeps the entry inside the "at least 1 trade" guardrail; the
  end-of-window flatten closes it.

Why fade instead of trend: a $160 round trip costs about 15 bps here (4 bps
fee + 2 bps slippage a side, ~2 bps of constant-product impact), so a
0.35–1.31% dislocation clears costs several times over, while 1-minute trend
rules whipsaw — the kit's EMA(8/21) baseline loses $141.71 on this dev
window. Parameters were selected on this dev window plus three earlier
24-hour dev windows of the same series, preferring the best worst window
over the best single window. See `TUNING.md`.

## Results

Official local grade (`node cli/makefun.mjs grade-local --driver process`,
run twice with identical hashes): **net PnL +7.926865 USDC**, 21 trades,
win rate 1.0, max drawdown 0.65%, fees 1.41 USDC, net PnL at 2x fees
+6.51 USDC, guardrails met, 0 rejected orders,
action_log_sha256 `765460fdd0282485c1d41587ca6902b3c7d57579b8c0dbaf0a7c0ff0c12dee85`.

Exact local backtest (`backtest.py`, integer replica of the harness fills;
segment PnL is the equity change across each segment):

| Window | Drift | Net PnL | Trades | Max DD | Halves | Quarters |
|--------|-------|---------|--------|--------|--------|----------|
| dev (this bounty) | −1.58% | **+$7.93** | 21 | 0.65% | +0.65 / +7.40 | −3.32 / +3.97 / +3.52 / +3.88 |
| 20261201-1800 | +2.66% | +$9.56 | 18 | 0.14% | +4.49 / +5.07 | +4.26 / +0.23 / +0.78 / +4.30 |
| 20261201-0200 | −0.79% | +$5.28 | 20 | 1.12% | +0.03 / +5.25 | −1.16 / +1.19 / −5.51 / +10.76 |
| 20261130-0200 | +0.17% | +$6.82 | 21 | 0.86% | −4.74 / +11.69 | +0.00 / −4.74 / +14.40 / −2.70 |

Baselines on the dev window for scale: hold-cash $0.00, buy-and-hold
−$18.41 (the dev window falls), EMA-cross baseline −$141.71. Synthetic
stress (seeded): −8% crash days −$12.88/−$17.28, +8% pump days
+$5.08/+$1.90, flat days 1 fallback trade (−$0.07/+$0.01), max drawdown
≤2.55% everywhere — guardrails hold on every scenario.

The dev gate needs net PnL above $0 on the dev window; this entry clears it
by $7.93. Ranking is decided on the unseen 24-hour race window after the
deadline, so the dev numbers are a gate check, not a forecast.

## Run it

The grader runs the bot as `python3 -P -s /bot/main.py` (Python 3.13,
`PYTHONHASHSEED=0`); it speaks newline-delimited JSON on stdin/stdout via
the vendored kit shim in `vendor/makefun_bars.py` (copied byte for byte).
Standard library only, no network, no files outside the repository, no
randomness, no wall clock — two runs on the same bars are byte-identical.

Local checks:

```
python3 backtest.py --stress   # exact backtest on 4 windows + stress days
python3 tune.py oat            # parameter sensitivity used to pick the config
# authoritative grade, from the unpacked kit directory:
node cli/makefun.mjs grade-local --kit . --bot <this repository> --driver process
```

## Files

- `main.py` — the bot (entrypoint).
- `vendor/makefun_bars.py` — kit SDK shim, byte-for-byte copy.
- `backtest.py` — exact integer backtester + baselines + stress generator.
- `tune.py` — parameter search that selected the shipped constants.
- `TUNING.md` — tuning log and selection rationale.
- `.makefun/owner.json` — entrant wallet claim file (public address only).
- `LICENSE` — MIT.

## Prize context

Pot $100 across 50 paid places ($20 / $11 / $7 / $5 / $3, then $2 for
6th–14th, $1 for 15th–50th); entering costs $0.25 USDC once per account.
That is a pot split across places, not expected winnings: a 15th–50th
finish nets $0.75 after the entry fee, and the previous edition of this
series drew thousands of submissions. The bot's job is to clear the dev
gate with margin and stay inside the guardrails on the race window; the
race window itself is unseen.
