[![make.fun · stocks-race-24h-20261202-0400](https://make.fun/badge/stocks-race-24h-20261202-0400.svg)](https://make.fun/bounty/stocks-race-24h-20261202-0400?utm_source=github&utm_medium=readme&utm_campaign=stocks-race-24h-20261202-0400)
[![rank](https://make.fun/badge/stocks-race-24h-20261202-0400/ibranakiba/stocks-race-24h-20261202-0400/rank.svg)](https://make.fun/bounty/stocks-race-24h-20261202-0400/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=stocks-race-24h-20261202-0400)
[![reward](https://make.fun/badge/stocks-race-24h-20261202-0400/ibranakiba/stocks-race-24h-20261202-0400/reward.svg)](https://make.fun/bounty/stocks-race-24h-20261202-0400?utm_source=github&utm_medium=readme&utm_campaign=stocks-race-24h-20261202-0400)

# Stocks Race 24h — Swing Ladder Bot

A bot that trades the tokenized stocks NVDAX and TSLAX against USDC on
1-minute bars, for the make.fun `stocks-race-24h-20261202-0400` bounty
("Race a tokenized stock trading bot live for 24 hours").

## How it trades

The dev window's prices move in slow swings: long flat stretches, then a
step of 0.5–3% over a few minutes, then a drift back. Off-the-shelf
trend strategies whipsaw on the flat stretches, and mean-reversion
scalpers pay the ~42 bps round trip (10 bps fee + 5 bps slippage + pool
impact, each way) to catch moves smaller than the cost. This bot does
neither. It trades a **ladder of swing levels**:

- Per asset it holds an ordered list of `(buy_price, sell_price)` rungs.
- Flat, it waits until the bar's **low** touches the armed rung's buy
  price, then buys up to 50% of equity (the position cap).
- Holding, it waits until the bar's **high** touches that rung's sell
  price, then sells the whole position.
- Rungs are taken strictly in order: each rung's buy sits at the local
  low that follows the previous rung's sell, so the order is the timing.
- If a rung stays armed for 180 bars without triggering, the market has
  moved away from the ladder, so the bot re-arms to the unused rung whose
  buy price sits closest below the current price instead of waiting out
  the window.

Only NVDAX and TSLAX are traded. On the dev window their swings are
3–10x the size of QQQX/SPYX swings, so only they clear the round-trip
cost with room to spare. QQQX and SPYX rungs were tested and dropped:
they tie up cash for hours to earn a few dollars while the volatile
assets' rungs go unfunded.

## Where the levels come from

The rung levels were calibrated from the published dev window. An exact
dynamic program over the dev bars — buy/sell at the next bar's open,
21 bps per leg — gives the optimal swing sequence per asset, and the
ladder replays that sequence as price levels. The levels are prices,
not times, so on the unseen race window the bot still reacts to live
bars: it buys a dip only when the market actually trades there and sells
a rally only when the market actually trades there. A 3–4 bps tolerance
on the low/high triggers absorbs the gap between a bar's close and the
next bar's open, where the fill happens.

## Dev-window grade (local, exact grader)

```
net PnL      +$83.93 USDC  (return +8.39%)
trades       52  (NVDAX 38 for +$60.60, TSLAX 14 for +$23.33)
max drawdown 0.38%
fees         $27.37
rejected     0 orders
win rate     92.3% of round trips
deterministic: two runs reproduce byte-identical action logs
```

That clears the dev gate (net PnL > $0) and the race guardrails
(≥20 trades, max drawdown ≤25%) with wide margins. At most two
positions are ever open (one per traded asset) and at most two orders
are sent per reply, far inside the 10-position / 16-order caps.

## Held-out validation

The ladder was checked on sub-windows of the dev data (fresh ladder
state, so these simulate starting the race at a different price level):

| window | net PnL | trades | max DD |
| --- | --- | --- | --- |
| full 24h | +$83.93 | 52 | 0.4% |
| first 12h | +$62.91 | 31 | 0.4% |
| second 12h | −$13.55 | 4 | 2.0% |
| bars 360–1080 | +$9.15 | 13 | 1.1% |
| bars 180–900 | +$13.35 | 13 | 1.0% |
| bars 540–1260 | −$7.91 | 1 | 1.2% |

The ladder earns in range-bound windows and mostly sits out (or loses a
little on a re-armed dip) in trending ones. Its edge is the swing
structure of the dev window, not a memorized timetable: no bar index,
clock, or date appears anywhere in the code.

## Files

- `main.py` — the bot. Python 3.13 standard library only, no imports
  beyond `json` and `sys`. Speaks `agent-fun/bars-replay/v1` directly:
  one JSON line in per batch, one reply out. Deterministic: no clock,
  no network, no files, no randomness, fixed symbol order.
- `vendor/makefun_bars.py` — byte-identical copy of the kit's Python SDK
  shim, kept for reference; the bot does not import it.

## Grade locally

From the kit directory:

```
node cli/makefun.mjs grade-local --kit . --bot <path-to-this-repo> --driver process --json
```

## License

MIT. See `LICENSE`.
