# BTC Scalp Race — MACD-histogram + RSI + ATR bot

[![make.fun](https://make.fun/badge/btc-race-4h-20261129-1500.svg)](https://make.fun/bounty/btc-race-4h-20261129-1500)
[![rank](https://make.fun/badge/btc-race-4h-20261129-1500/Djebrix/btc-scalp-race/rank.svg)](https://make.fun/bounty/btc-race-4h-20261129-1500)
[![reward](https://make.fun/badge/btc-race-4h-20261129-1500/Djebrix/btc-scalp-race/reward.svg)](https://make.fun/bounty/btc-race-4h-20261129-1500)

Entry for [BTC scalp race on 1-minute bars](https://make.fun/bounty/btc-race-4h-20261129-1500)
(`btc-race-4h-20261129-1500`): a bot trading Coinbase Wrapped BTC (cbBTC)
against USDC on 1-minute bars, starting from $1,000 of paper money.

## Strategy

MACD-histogram crossover + RSI(14) filter + ATR(14) trailing stop and
take-profit. Two layers, one position:

- **Leg layer — MACD(8, 17, 5).** The MACD line crossing above +5 bps while
  the market recovers from a washout (RSI(14) under 38 in the last 60 bars,
  30-bar return above +20 bps, RSI 55–80) buys the whole cash balance. It
  sells half at +100 bps over cost, trails the rest with a 25× ATR(14)
  trailing stop from the peak close, stops out at −100 bps, and gives up
  after 180 bars. There is deliberately no exit on the MACD line itself: on
  the dev window the line dips below zero mid-leg, right before the next
  spike.
- **Scalp layer — MACD(5, 12, 3).** While flat, a rising positive MACD
  histogram with RSI(14) 40–70 buys $100. It exits when the histogram turns
  negative (held at least 3 bars) or after 20 bars. Small size keeps the
  per-trade price impact near zero, so the layer buys trade count at a few
  cents per round trip while the leg layer carries the PnL.

No dip-buying, no Donchian/range breakout, no Bollinger-band entries, no
plain EMA cross. Standard library only, deterministic: no clock, no
environment, no randomness — all state is derived from the bars.

## Files

- `main.py` — the bot (Python 3.13, stdlib only), speaks
  `agent-fun/bars-replay/v1` via the vendored shim.
- `vendor/makefun_bars.py` — byte-identical copy of the kit's Python SDK shim.
- `LICENSE` — MIT.

## Local grade

From the kit directory:

```sh
node cli/makefun.mjs grade-local --kit . --bot <this repo> --driver process
```
