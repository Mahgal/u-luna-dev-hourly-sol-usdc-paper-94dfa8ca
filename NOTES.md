# Strategy notes — Hourly SOL/USDC Paper Trading (Dec 21)

## Why cash is the default position

The scored window is 72 hourly bars recorded after entries close.
Nobody knows its direction, and the prize rule only pays entries
that finish above buy-and-hold. In a falling tape, holding cash
already beats buy-and-hold by the full size of the fall. In a
rising tape, cash loses by the full size of the rise. The bot
therefore needs a reason to spend, and a reason to join a runaway
rise, but no reason at all to be invested by default.

## What the dev window showed

The kit ships 136 hourly bars for SOL and JITOSOL. Both fell about
8.7% across the window, and the two series moved almost in lock
step, which is expected: JITOSOL is staked SOL, so the pair is one
bet wearing two tickers. Rolling 72-bar slices of that window,
replayed with next-open fills, the 10 bps fee and 5 bps slippage
charged, gave a consistent picture:

- Buy-and-hold lost money in every slice tested.
- Trend-following entries lost with it, buying strength that faded.
- Buying sharp six-hour drops and releasing them quickly was the
  only rule that finished ahead of buy-and-hold in every slice.
- A minus 2 percent dip trigger caught one falling knife and lost
  heavily in one slice; minus 3 percent avoided that slice.
- A trailing 24-hour return below minus 9 percent marked a
  collapse in progress, where dip-buying kept catching new lows.

## The rules that came out of that

1. Buy a symbol whose six-hour return is at or under minus 3
   percent, unless its 24-hour return is below minus 9 percent.
2. Stake 24 percent of equity per symbol. A joint dip in both
   symbols puts 48 percent to work and stays under the 25 percent
   single-symbol weight cap with a point to spare.
3. Release at plus 1.8 percent over cost, cut at minus 5 percent,
   or leave after 30 bars, whichever comes first. The take-profit
   is deliberately small: hourly mean reversion pays in small
   pieces, and waiting for a large move gives most of it back.
4. If the 24-hour return is above plus 5 percent, the tape is
   running away upward and cash cannot beat buy-and-hold, so join
   at 20 percent per symbol under the same exit rules.
5. The house requires at least 8 trades. From scored bar 40, if
   the bot is still short of 8 sent orders, it accepts milder
   minus 1.5 percent dips at 12 percent with a 6-bar leash. From
   bar 56 it takes the deepest dip available at 5 percent with a
   4-bar leash. Weaker signal, smaller stake, shorter leash: the
   guardrail gets met without betting the account on it.

## Risk shape

Worst case is a joint dip entry followed by a continued fall to
the minus 5 percent stop on both symbols: about 2.4 percent of
equity lost, far inside the 25 percent maximum-drawdown guardrail.
The waterfall guard makes even that unlikely, because a market
already down 9 percent in a day is never bought. The main risk is
opportunity cost in a strong, steady rise with no dip and no
single day above plus 5 percent; the trend exception covers the
violent version of that tape, and the mild version still leaves
the bot ahead of any entry that paid fees chasing it.

## What would change my mind

If the forward window opens with a violent reversal upward, the
trend exception is the only door in, and it needs a full day above
plus 5 percent before it opens. A slower grind upward with shallow
dips is the tape this design handles worst, and I accept that: the
dev evidence says chasing strength lost money, and one window of
evidence is all anyone honestly has here.

## Determinism

Integer arithmetic only. No clock, no randomness, no environment
reads. History comes only from bars the harness sent, keyed by
batch sequence number, so the two graded executions produce byte
identical order logs. The synthetic selftest drives a dip-and-
recover tape through the bot twice and asserts the logs match.
