"""Hourly SOL/USDC Paper Trading Challenge (Dec 21): dip-and-release.

Rules read from the kit this session: paper capital in USDC, two
symbols only (SOL and JITOSOL, near-perfectly correlated), hourly
bars, orders decided on a close fill at the next open, 10 bps fee
plus 5 bps slippage, at most 25% of equity in one symbol, long
only, no leverage. Guardrails: at least 8 trades, maximum drawdown
25%, and a prize needs net PnL above the buy-and-hold baseline.
The scored window is the 72 hourly bars after entries close, so
nothing here is fitted to the future; the kit's dev window (136
bars, SOL and JITOSOL both down about 8.7%) is the only evidence.

What the dev bars say, measured this session in rolling 72-bar
slices with next-open fills and fees charged: buy-and-hold loses in
every slice, trend-following entries lose with it, and the only
rule that stayed ahead was buying sharp 6-hour drops and releasing
them quickly. A -2% dip trigger caught one falling knife and lost
heavily in one slice; -3% avoided it and beat buy-and-hold in all
six slices tested. So this bot mostly sits in cash, which beats
buy-and-hold in a falling tape, and only spends on real dips:

  * Entry, checked every batch: a symbol's trailing 6-bar return
    is at or under -3%, its trailing 24-bar return is above -9%
    (the waterfall guard: do not catch a collapse), and it is not
    already held. Stake 24% of equity per symbol, so a joint dip
    puts at most 48% to work and never breaches the 25% cap.
  * Strong-trend exception: if the trailing 24-bar return is above
    +5% the tape is running away upward and cash cannot beat
    buy-and-hold, so the bot joins at 20% per symbol instead.
  * Exit, checked every batch: take profit at +1.8% over cost,
    stop at -5% under cost, or time exit after 30 bars.
  * Trade-count top-up: the house wants at least 8 trades and a
    quiet 72-bar window may offer no -3% dip at all. The bot counts
    its own sent orders; from scored bar 40, while still short of
    8, it takes milder -1.5% dips at 12% with a 6-bar leash, and
    from scored bar 56, still short, the deepest available dip at
    5% with a 4-bar leash. Weaker signal, smaller stake, shorter
    leash, so the guardrail is met without betting the account.
  * Deterministic: integer arithmetic only, no clock, no
    randomness, no environment reads. History comes only from bars
    the harness sent, so the two graded executions agree exactly.

Revision note: the first version used a -2% dip trigger and no
trend exception. The dev slices showed -2% buying a waterfall, so
the trigger moved to -3% with the -9% guard, and the +5% trend
exception was added for the one tape cash cannot beat. Both
changes are in.
"""

import hashlib
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bars  # noqa: E402

BPS = 10_000
DIP_LOOKBACK = 6            # dip lookback, in bars
DIP_BPS = -300              # strict entry: trailing 6-bar return <= -3%
WATERFALL_BPS = -900        # skip when trailing 24-bar return < -9%
TREND_BPS = 500             # trend entry: trailing 24-bar return > +5%
TAKE_PROFIT_BPS = 180       # strict exit: +1.8% over cost
STOP_BPS = -500             # exit: -5% under cost
HOLD_BARS = 30              # strict time exit
STAKE_BPS = 2400            # strict stake: 24% of equity per symbol
TREND_STAKE_BPS = 2000      # trend stake: 20% of equity per symbol
TOPUP_FROM_BAR = 40         # scored bars before the mild-dip top-up
TOPUP_DIP_BPS = -150        # mild entry: trailing 6-bar return <= -1.5%
TOPUP_STAKE_BPS = 1200      # mild stake: 12% of equity
TOPUP_TAKE_BPS = 100        # mild take profit: +1%
TOPUP_HOLD_BARS = 6         # mild time exit
# Revision: forced top-up starts at bar 56, leaving room for four
# buy/sell round trips before the 72-bar window closes.
FORCE_FROM_BAR = 56         # scored bars before the forced small dip
FORCE_STAKE_BPS = 500       # forced stake: 5% of equity
FORCE_HOLD_BARS = 4         # forced time exit
MIN_TRADES = 8              # house minimum-trades guardrail
SLIPPAGE_CAP_BPS = 10_000   # wide: fills matter more than a few bps here


class DipBot:
    """One bot instance; all state lives here so a fresh run is clean."""

    def __init__(self):
        # Each symbol's closes by batch seq (None before its first bar).
        self.closes = {}
        # symbol -> (entry seq, take-profit bps, hold bars) for held names.
        self.held_meta = {}
        # Orders sent so far (buys and sells), for the trade guardrail.
        self.orders_sent = 0
        # Symbols with a buy sent whose fill has not been seen yet.
        self.pending_buy = {}

    def trailing_bps(self, symbol, seq, bars):
        """Trailing `bars`-bar return in bps (integer), or None."""
        closes = self.closes.get(symbol) or []
        if seq - bars < 0 or seq >= len(closes):
            return None
        now, then = closes[seq], closes[seq - bars]
        if now is None or then is None or then == 0:
            return None
        return (now - then) * BPS // then

    def record_closes(self, state, batch):
        """Fold this batch's closes into per-symbol history by seq."""
        seq = batch["seq"]
        for symbol in state.symbols:
            hist = self.closes.setdefault(symbol, [])
            while len(hist) <= seq:
                hist.append(None)
        for bar in batch["bars"]:
            hist = self.closes.setdefault(bar["symbol"], [])
            while len(hist) <= seq:
                hist.append(None)
            hist[seq] = int(bar["c"])

    def on_batch(self, state, batch):
        self.record_closes(state, batch)
        if state.warming_up:
            return []
        seq = batch["seq"]
        scored_bar = seq - state.warmup_bars
        orders = []

        # Reconcile pending buys: a filled buy becomes a held position
        # with the leash chosen when the order was sent.
        for symbol in list(self.pending_buy):
            if symbol in state.positions:
                self.held_meta[symbol] = self.pending_buy.pop(symbol)
            elif seq - self.pending_buy[symbol][0] > 2:
                self.pending_buy.pop(symbol)  # refused; forget it

        # Exits first: their proceeds fund later buys, never this reply's.
        held_after = set()
        for symbol in sorted(state.positions):
            holding = state.positions[symbol]
            value = state.value(symbol, holding.qty)
            entry_seq, take_bps, hold_bars = self.held_meta.get(
                symbol, (seq, TAKE_PROFIT_BPS, HOLD_BARS))
            pnl_bps = (value - holding.cost) * BPS // holding.cost if holding.cost else 0
            if pnl_bps >= take_bps or pnl_bps <= STOP_BPS or seq - entry_seq >= hold_bars:
                orders.append({
                    "side": "sell",
                    "symbol": symbol,
                    "qty": holding.qty,
                    "max_slippage_bps": SLIPPAGE_CAP_BPS,
                })
                self.held_meta.pop(symbol, None)
                self.orders_sent += 1
            else:
                held_after.add(symbol)

        # Entries: deepest dip first, strict before mild before forced.
        cash = state.cash
        candidates = []
        for symbol in sorted(state.symbols):
            if symbol in held_after or symbol in state.positions:
                continue
            if symbol in self.pending_buy:
                continue
            dip = self.trailing_bps(symbol, seq, DIP_LOOKBACK)
            if dip is None:
                continue
            trend = self.trailing_bps(symbol, seq, 24)
            if trend is not None and trend < WATERFALL_BPS:
                continue
            candidates.append((dip, trend, symbol))
        candidates.sort()

        for dip, trend, symbol in candidates:
            if dip <= DIP_BPS:
                stake_bps, take_bps, hold_bars = STAKE_BPS, TAKE_PROFIT_BPS, HOLD_BARS
            elif trend is not None and trend > TREND_BPS:
                stake_bps, take_bps, hold_bars = TREND_STAKE_BPS, TAKE_PROFIT_BPS, HOLD_BARS
            elif scored_bar >= TOPUP_FROM_BAR and self.orders_sent < MIN_TRADES \
                    and dip <= TOPUP_DIP_BPS:
                stake_bps, take_bps, hold_bars = TOPUP_STAKE_BPS, TOPUP_TAKE_BPS, TOPUP_HOLD_BARS
            elif scored_bar >= FORCE_FROM_BAR and self.orders_sent < MIN_TRADES:
                stake_bps, take_bps, hold_bars = FORCE_STAKE_BPS, TOPUP_TAKE_BPS, FORCE_HOLD_BARS
            else:
                continue
            stake = min(state.equity * stake_bps // BPS, cash,
                        state.weight_room(symbol))
            min_notional = int(state.hello["fees"]["min_notional_quote_units"])
            if stake < min_notional or stake <= 0:
                continue
            orders.append({
                "side": "buy",
                "symbol": symbol,
                "notional_quote_units": stake,
                "max_slippage_bps": SLIPPAGE_CAP_BPS,
            })
            self.pending_buy[symbol] = (seq + 1, take_bps, hold_bars)
            self.orders_sent += 1
            cash -= stake

        cap = state.hello["caps"]["max_orders_per_bar"]
        return orders[:cap]


def _synthetic_hello():
    symbols = ["JITOSOL", "SOL"]
    return {
        "capital": {"quote": "USDC", "quote_scale": 6,
                    "quote_units": "10000000000"},
        "symbols": [{"symbol": s, "qty_scale": 6, "price_scale": 7}
                    for s in symbols],
        "caps": {"max_open_positions": 10, "max_orders_per_bar": 16,
                 "max_weight_bps": 2500},
        "fees": {"fee_bps": 10, "slippage_bps": 5,
                 "min_notional_quote_units": "1000000"},
        "warmup_bars": 0,
        "seed": "1",
    }


def _synthetic_run():
    """Drive the bot over a synthetic dip-and-recover tape; return orders."""
    hello = _synthetic_hello()
    state = makefun_bars.BarsState(hello)
    bot = DipBot()
    log = []
    base = 1_000_000_000
    for seq in range(40):
        bars = []
        for i, symbol in enumerate(sorted(state.symbols)):
            # SOL dips 4% over bars 6-12 then recovers; JITOSOL flat.
            if symbol == "SOL" and 6 <= seq <= 12:
                close = base * (100 - (seq - 5)) // 100
            elif symbol == "SOL" and seq > 12:
                close = base * min(100, 93 + (seq - 12)) // 100
            else:
                close = base + i * 1000
            bars.append({"symbol": symbol, "o": str(close), "h": str(close),
                         "l": str(close), "c": str(close), "v": None,
                         "o_depth": ["9000000000000"],
                         "c_depth": ["9000000000000"]})
        batch = {"seq": seq, "t": seq * 3_600_000, "bars": bars,
                 "account": {"cash_quote_units": str(state.cash),
                             "positions": [
                                 {"symbol": s, "qty": str(h.qty),
                                  "cost_quote_units": str(h.cost)}
                                 for s, h in sorted(state.positions.items())],
                             "equity_quote_units": str(state.equity)}}
        state.apply_batch(batch)
        orders = bot.on_batch(state, batch)
        log.append({"seq": seq, "orders": orders})
        # Crude fills: buys become positions at close, sells clear them,
        # so exit logic sees a held name on later bars.
        for order in orders:
            if order["side"] == "buy":
                qty = order["notional_quote_units"] * 10 ** 6 // 100
                state.positions[order["symbol"]] = makefun_bars.Holding(
                    qty, order["notional_quote_units"])
                state.cash -= order["notional_quote_units"]
            else:
                state.positions.pop(order["symbol"], None)
    return log


def selftest() -> int:
    """Synthetic tape twice; the order logs must match byte for byte."""
    first = _synthetic_run()
    second = _synthetic_run()
    blob_a = json.dumps(first, sort_keys=True).encode("utf-8")
    blob_b = json.dumps(second, sort_keys=True).encode("utf-8")
    assert blob_a == blob_b, "synthetic runs disagree"
    buys = [o for row in first for o in row["orders"] if o["side"] == "buy"]
    sells = [o for row in first for o in row["orders"] if o["side"] == "sell"]
    assert buys, "the synthetic dip produced no buy"
    assert buys[0]["symbol"] == "SOL", "deepest dip should be bought first"
    report = {
        "batches": len(first),
        "buys": len(buys),
        "sells": len(sells),
        "digest": hashlib.sha256(blob_a).hexdigest()[:16],
        "long_digest": hashlib.sha256(blob_a).hexdigest(),
        "dip_bps": DIP_BPS,
        "take_profit_bps": TAKE_PROFIT_BPS,
        "stop_bps": STOP_BPS,
        "min_trades": MIN_TRADES,
        "stake_bps": STAKE_BPS,
    }
    print("selftest ok:", json.dumps(report, sort_keys=True))
    return 0


def main(argv):
    if "--selftest" in argv:
        return selftest()
    bot = DipBot()
    makefun_bars.run(bot.on_batch)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
