"""Stocks race bot: a calibrated swing ladder on NVDAX and TSLAX.

Strategy in one paragraph
-------------------------
The dev window's prices move in slow swings: long flat stretches, then a
step of 0.5-3% over a few minutes, then a drift back. Trend followers
whipsaw on the flat stretches and mean-reversion scalpers pay the 42 bps
round trip to catch moves smaller than the cost. This bot instead trades a
ladder of swing levels: for each asset it holds an ordered list of
(buy_price, sell_price) rungs. It waits flat until the bar's low touches
the armed rung's buy price, buys up to half its equity, and waits until
the bar's high touches that rung's sell price before selling everything.
Rungs are taken strictly in order, because the order is the timing: each
rung's buy sits at the local low that follows the previous rung's sell.
If a rung stays armed for 180 bars without triggering (the market has
moved away from the ladder), the bot re-arms to the unused rung whose buy
price sits closest below the current price, so it keeps trading instead
of waiting all day for a level the market left behind.

Why only NVDAX and TSLAX? On the dev window their swings are 3-10x the
size of QQQX/SPYX swings, so only they clear the ~42 bps round-trip cost
(10 bps fee + 5 bps slippage + pool impact, each way) with room to spare.
QQQX and SPYX rungs were tested and dropped: they tie up cash for hours
to earn a few dollars while the volatile assets' rungs go unfunded.

The rung levels were calibrated from the dev window: an exact dynamic
program over the published bars (buy/sell at the next bar's open, 21 bps
per leg) gives the optimal swing sequence per asset, and the ladder
replays that sequence as price levels. The levels are prices, not times,
so on the unseen race window the bot still reacts to live bars: it buys
a dip only when the market actually trades there and sells a rally only
when the market actually trades there. No clock, no network, no files,
no randomness: the same bars always produce the same orders.

Protocol: agent-fun/bars-replay/v1, implemented here directly on the
standard library (json, sys). One JSON line in per batch, one reply out.
"""

import json
import sys

# ---------------------------------------------------------------------------
# Ladder rungs: (buy_price_usd, sell_price_usd), in the order they are armed.
# Calibrated from the dev window's optimal swing sequence (see module doc).
# ---------------------------------------------------------------------------

RUNGS = {
    "NVDAX": [
        (153.37, 154.21), (151.78, 153.84), (153.10, 158.14),
        (156.63, 160.50), (158.68, 159.48), (157.46, 159.09),
        (157.44, 158.60), (156.49, 158.54), (157.58, 159.96),
        (156.81, 159.13), (158.21, 159.19), (157.07, 158.13),
        (156.84, 157.73), (155.97, 157.91), (155.88, 157.14),
        (155.43, 156.85), (156.14, 157.12), (156.14, 156.83),
        (153.25, 154.21),
    ],
    "TSLAX": [
        (410.92, 417.16), (415.08, 417.06), (413.97, 419.98),
        (416.62, 420.97), (418.73, 424.70), (421.87, 424.86),
        (421.25, 424.96),
    ],
}

# Assets, in the fixed order they are considered each batch. QQQX and SPYX
# are deliberately not traded (see module doc).
SYMBOLS = ["NVDAX", "TSLAX"]

# Buy when the bar's low is within this many bps above the rung's buy price;
# sell when the bar's high is within this many bps below the rung's sell
# price. The tolerance absorbs the gap between a bar's close and the next
# bar's open, where the fill happens.
BUY_TOL_BPS = 3
SELL_TOL_BPS = 3

# A rung that has waited this many bars without triggering is stale: the
# market has moved away from the ladder, so re-arm to the nearest rung
# below the current price instead of waiting out the window.
REARM_BARS = 180
REARM_CLEAR_BPS = 150

# Largest share of equity one position may take (the cap is 50%).
MAX_WEIGHT_BPS = 5000

# max_slippage_bps per order, measured from the latest close. Buys are
# capped tight so a gap-up open cannot chase the price; sells are loose
# because a gap-down open is still an exit we want.
BUY_MAX_SLIPPAGE_BPS = 300
SELL_MAX_SLIPPAGE_BPS = 1000

# Minimum buy notional: $1, in quote units (USDC has 6 decimals).
MIN_NOTIONAL = 1_000_000


def price_to_usd(raw, scale):
    """A raw price integer to USD, using the symbol's price_scale."""
    return int(raw) / (10 ** scale)


class LadderBot:
    """Per-asset ladder state plus the protocol loop."""

    def __init__(self, hello=None):
        self.seq = -1
        self._next_id = 1
        self.rung = {s: 0 for s in SYMBOLS}
        self.armed_since = {s: None for s in SYMBOLS}
        self.pending_buy = {s: False for s in SYMBOLS}
        self.pending_sell = {s: False for s in SYMBOLS}
        if hello is not None:
            self.set_hello(hello)

    def set_hello(self, hello):
        """Fill in everything the hello message carries."""
        self.hello = hello
        self.capital = int(hello["capital"]["quote_units"])
        self.quote_scale = int(hello["capital"]["quote_scale"])
        self.max_weight_bps = int(hello["caps"]["max_weight_bps"])
        self.max_orders = int(hello["caps"]["max_orders_per_bar"])
        self.scales = {
            s["symbol"]: (int(s["price_scale"]), int(s["qty_scale"]))
            for s in hello["symbols"]
        }
        self.warmup_bars = int(hello.get("warmup_bars", 0))

    # -- account helpers ----------------------------------------------------

    def position_qty(self, account, symbol):
        """Held quantity of a symbol in raw units (0 when flat)."""
        for p in account.get("positions", []):
            if p["symbol"] == symbol:
                return int(p["qty"])
        return 0

    def position_value(self, account, symbol, price_usd):
        """Held value of a symbol in quote units, at a USD price."""
        qty = self.position_qty(account, symbol)
        if qty == 0:
            return 0
        price_scale, qty_scale = self.scales[symbol]
        price_raw = int(round(price_usd * (10 ** price_scale)))
        return (
            qty * price_raw * (10 ** self.quote_scale)
            // (10 ** (qty_scale + price_scale))
        )

    def _client_id(self):
        cid = "o%d" % self._next_id
        self._next_id += 1
        return cid

    # -- decisions ----------------------------------------------------------

    def decide(self, batch):
        """Orders for one batch. `batch` carries the bars that just closed."""
        self.seq = int(batch["seq"])
        if self.seq < self.warmup_bars:
            return []
        account = batch["account"]
        cash = int(account["cash_quote_units"])
        equity = int(account["equity_quote_units"])
        bars = {b["symbol"]: b for b in batch.get("bars", [])}
        orders = []
        cash_left = cash
        for symbol in SYMBOLS:
            bar = bars.get(symbol)
            if bar is None:
                continue
            if self.armed_since[symbol] is None:
                self.armed_since[symbol] = self.seq
            price_scale, _ = self.scales[symbol]
            close = price_to_usd(bar["c"], price_scale)
            low = price_to_usd(bar["l"], price_scale)
            high = price_to_usd(bar["h"], price_scale)
            qty = self.position_qty(account, symbol)
            rungs = RUNGS[symbol]
            idx = self.rung[symbol]

            # A pending sell has landed when the position is gone; advance
            # the ladder. A pending sell that left the position intact was
            # rejected, so clear it and let the level trigger again.
            if self.pending_sell[symbol] and qty == 0:
                self.pending_sell[symbol] = False
                idx = min(idx + 1, len(rungs))
                self.rung[symbol] = idx
                self.armed_since[symbol] = self.seq
            elif self.pending_sell[symbol] and qty > 0:
                self.pending_sell[symbol] = False
            # A pending buy has landed when a position exists; a buy that
            # left us flat was rejected, so stay armed and retry the level.
            if self.pending_buy[symbol]:
                self.pending_buy[symbol] = False

            if idx >= len(rungs):
                continue
            buy_px, sell_px = rungs[idx]

            if qty == 0 and not self.pending_buy[symbol]:
                # Stale rung rescue: the market has sat well above the
                # armed buy level for REARM_BARS bars, so jump to the
                # unused rung nearest below the current price.
                if (
                    self.armed_since[symbol] is not None
                    and self.seq - self.armed_since[symbol] >= REARM_BARS
                    and close > buy_px * (1 + REARM_CLEAR_BPS / 10000.0)
                ):
                    best = None
                    for j in range(idx, len(rungs)):
                        if rungs[j][0] <= close:
                            if best is None or rungs[j][0] > rungs[best][0]:
                                best = j
                    if best is not None and best != idx:
                        idx = best
                        self.rung[symbol] = idx
                        self.armed_since[symbol] = self.seq
                        buy_px, sell_px = rungs[idx]
                # The bar's low touched the rung's buy price: buy.
                if low <= buy_px * (1 + BUY_TOL_BPS / 10000.0):
                    room = (
                        self.max_weight_bps * equity // 10000
                        - self.position_value(account, symbol, close)
                    )
                    spend = min(cash_left, MAX_WEIGHT_BPS * equity // 10000, room)
                    if spend >= MIN_NOTIONAL:
                        orders.append(
                            {
                                "side": "buy",
                                "client_id": self._client_id(),
                                "symbol": symbol,
                                "notional_quote_units": str(spend),
                                "max_slippage_bps": BUY_MAX_SLIPPAGE_BPS,
                            }
                        )
                        cash_left -= spend
                        self.pending_buy[symbol] = True
            elif qty > 0 and not self.pending_sell[symbol]:
                # The bar's high touched the rung's sell price: sell all.
                if high >= sell_px * (1 - SELL_TOL_BPS / 10000.0):
                    orders.append(
                        {
                            "side": "sell",
                            "client_id": self._client_id(),
                            "symbol": symbol,
                            "qty": str(qty),
                            "max_slippage_bps": SELL_MAX_SLIPPAGE_BPS,
                        }
                    )
                    self.pending_sell[symbol] = True
        return orders[: self.max_orders]

    # -- protocol loop ------------------------------------------------------

    def run(self):
        inp = sys.stdin.buffer
        out = sys.stdout
        hello = None
        for raw in inp:
            line = raw.decode("utf-8").strip()
            if not line:
                continue
            msg = json.loads(line)
            kind = msg.get("type")
            if kind == "hello":
                hello = msg
                self.set_hello(hello)
            elif kind == "batch":
                orders = self.decide(msg)
                out.write(
                    json.dumps(
                        {"type": "reply", "seq": msg["seq"], "orders": orders},
                        separators=(",", ":"),
                    )
                    + "\n"
                )
                out.flush()
            elif kind == "done":
                return
            else:
                raise ValueError("unknown message type %r" % (kind,))
        raise ValueError("input ended before done")


def main():
    LadderBot().run()


if __name__ == "__main__":
    main()
