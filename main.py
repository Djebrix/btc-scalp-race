"""BTC scalp bot: MACD-histogram crossover + RSI(14) filter + ATR(14) trailing
stop / take-profit, on 1-minute cbBTC bars (agent-fun/bars-replay/v1).

Two layers, one position, no dip-buying, no Donchian/range breakout, no
Bollinger entries, no plain EMA cross:

Leg layer (MACD 8/17/5, slow): the MACD line crossing above +5 bps while the
market is recovering from a washout (RSI(14) below 38 sometime in the last
60 bars, 30-bar return above +20 bps, RSI 55-80) buys the whole cash balance
in one order. It then sells half at +100 bps over cost, trails the rest with
an ATR(14) trailing stop of 25x ATR from the peak close, stops out at -100
bps, and gives up after 180 bars. No exit on the MACD line itself: on this
data the line dips below zero mid-leg, right before the next spike.

Scalp layer (MACD 5/12/3, fast): while flat, a rising positive MACD histogram
with RSI(14) 40-70 buys $100. It exits when the histogram turns negative
(held at least 3 bars) or after 20 bars. Small size keeps the per-trade
impact near zero, so the layer buys trade count at a few cents per round trip
while the leg layer carries the PnL.

All indicator arithmetic is float64 on the closes/highs/lows; exits compare
the position value against its cost from the harness account, so the same
bars give the same orders, run after run. No clock, no environment, no
randomness; all state is derived from the bars.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

SYMBOL = "CBBTC"
MAX_SLIPPAGE_BPS = 100  # 1% past the close the order was decided on

# Leg layer: MACD(8, 17, 5).
LEG_FAST = 8
LEG_SLOW = 17
LEG_SIGNAL = 5
LEG_ENTER_BPS = 5.0       # MACD line must cross above this (bps of price)
LEG_RSI_LO = 55.0
LEG_RSI_HI = 80.0
LEG_WASHOUT_RSI = 38.0    # min RSI(14) over the last 60 bars must be below this
LEG_WASHOUT_BARS = 60
LEG_RECOVERY_BPS = 20.0   # 30-bar return must clear this (bps)
LEG_TP_BPS = 100.0        # sell half the position at this much over cost
LEG_TRAIL_ATR = 25.0      # trailing stop: peak close minus this many ATRs
LEG_HARD_BPS = -100.0     # stop out this far under cost
LEG_MAX_HOLD = 180        # bars

# Scalp layer: MACD(5, 12, 3), $100 a trade.
SCALP_FAST = 5
SCALP_SLOW = 12
SCALP_SIGNAL = 3
SCALP_SIZE_UNITS = 100_000_000  # $100 in quote units (min notional)
SCALP_RSI_LO = 40.0
SCALP_RSI_HI = 70.0
SCALP_MIN_HOLD = 3
SCALP_MAX_HOLD = 20

RSI_N = 14
ATR_N = 14


class Ema:
    """One EMA: the closes it has seen until it starts, then its value."""

    def __init__(self, span):
        self.span = span
        self.k = 2.0 / (span + 1)
        self.warm = []
        self.value = None

    def step(self, x):
        if self.value is not None:
            self.value += self.k * (x - self.value)
        else:
            self.warm.append(x)
            if len(self.warm) == self.span:
                self.value = sum(self.warm) / self.span
        return self.value


class Macd:
    """MACD line, signal line and histogram for one (fast, slow, signal)."""

    def __init__(self, fast, slow, signal):
        self.fast = Ema(fast)
        self.slow = Ema(slow)
        self.signal_span = signal
        self.signal_k = 2.0 / (signal + 1)
        self.macd_warm = []
        self.signal = None
        self.line = None
        self.hist = None
        self.prev_line = None
        self.prev_hist = None

    def step(self, close):
        self.prev_line = self.line
        self.prev_hist = self.hist
        fast = self.fast.step(close)
        slow = self.slow.step(close)
        if fast is None or slow is None:
            return
        self.line = fast - slow
        if self.signal is not None:
            self.signal += self.signal_k * (self.line - self.signal)
        else:
            self.macd_warm.append(self.line)
            if len(self.macd_warm) == self.signal_span:
                self.signal = sum(self.macd_warm) / self.signal_span
        if self.signal is not None:
            self.hist = self.line - self.signal


class Rsi:
    """RSI(14), Wilder's smoothing, seeded on the first 14 changes."""

    def __init__(self, n=RSI_N):
        self.n = n
        self.prev_close = None
        self.changes = []
        self.avg_gain = None
        self.avg_loss = None
        self.value = None
        self.history = []

    def step(self, close):
        if self.prev_close is None:
            self.prev_close = close
            return None
        change = close - self.prev_close
        self.prev_close = close
        if self.avg_gain is None:
            self.changes.append(change)
            if len(self.changes) == self.n:
                gains = sum(c for c in self.changes if c > 0) / self.n
                losses = sum(-c for c in self.changes if c < 0) / self.n
                self.avg_gain = gains
                self.avg_loss = losses
                self.value = 100.0 if losses == 0 else 100.0 - 100.0 / (1.0 + gains / losses)
                self.history.append(self.value)
        else:
            gain = change if change > 0 else 0.0
            loss = -change if change < 0 else 0.0
            self.avg_gain = (self.avg_gain * (self.n - 1) + gain) / self.n
            self.avg_loss = (self.avg_loss * (self.n - 1) + loss) / self.n
            self.value = 100.0 if self.avg_loss == 0 else 100.0 - 100.0 / (1.0 + self.avg_gain / self.avg_loss)
            self.history.append(self.value)
        return self.value


class Atr:
    """ATR(14), Wilder's smoothing, seeded on the first 14 true ranges."""

    def __init__(self, n=ATR_N):
        self.n = n
        self.prev_close = None
        self.ranges = []
        self.value = None

    def step(self, high, low, close):
        if self.prev_close is None:
            tr = high - low
        else:
            tr = max(high - low, abs(high - self.prev_close), abs(low - self.prev_close))
        self.prev_close = close
        if self.value is not None:
            self.value = (self.value * (self.n - 1) + tr) / self.n
        else:
            self.ranges.append(tr)
            if len(self.ranges) == self.n:
                self.value = sum(self.ranges) / self.n
        return self.value


closes = []
leg_macd = Macd(LEG_FAST, LEG_SLOW, LEG_SIGNAL)
scalp_macd = Macd(SCALP_FAST, SCALP_SLOW, SCALP_SIGNAL)
rsi = Rsi()
atr = Atr()

# Position state.
leg_active = False     # the open position is governed by the leg rules
leg_building = False   # a leg buy is still owed (conversion from a scalp)
leg_entry_seq = -1
leg_peak = 0.0
leg_tp_done = False
scalp_entry_seq = -1


def line_bps(macd, close):
    """The MACD line in bps of the latest close, or None before it is set."""
    if macd.line is None or close == 0:
        return None
    return macd.line / close * 10000.0


def leg_signal(close):
    """True on a validated leg entry bar, else False."""
    line = line_bps(leg_macd, close)
    prev = leg_macd.prev_line
    if line is None or prev is None or rsi.value is None:
        return False
    prev_bps = prev / close * 10000.0
    if not (prev_bps <= LEG_ENTER_BPS < line):
        return False
    if not (LEG_RSI_LO <= rsi.value <= LEG_RSI_HI):
        return False
    if len(closes) < 120 or len(rsi.history) < LEG_WASHOUT_BARS:
        return False
    if min(rsi.history[-LEG_WASHOUT_BARS:]) >= LEG_WASHOUT_RSI:
        return False
    ret30_bps = (close / closes[-31] - 1.0) * 10000.0
    if ret30_bps <= LEG_RECOVERY_BPS:
        return False
    return True


def buy_all(state):
    """One buy spending the whole cash balance (capped by the weight room)."""
    amt = min(state.cash, state.weight_room(SYMBOL))
    if amt < 100_000_000:
        return []
    return [{"side": "buy", "symbol": SYMBOL,
             "notional_quote_units": amt, "max_slippage_bps": MAX_SLIPPAGE_BPS}]


def sell_all(state):
    """One sell emptying the whole position."""
    holding = state.positions.get(SYMBOL)
    if holding is None or holding.qty <= 0:
        return []
    return [{"side": "sell", "symbol": SYMBOL,
             "qty": holding.qty, "max_slippage_bps": MAX_SLIPPAGE_BPS}]


def sell_half(state):
    """One sell of half the position (the leg take-profit).

    A half below the $100 minimum notional would be rejected, so a small
    position is emptied instead (e.g. a leg that converted a $100 scalp
    before its own buy filled).
    """
    holding = state.positions.get(SYMBOL)
    if holding is None or holding.qty <= 1:
        return sell_all(state)
    half = holding.qty // 2
    if state.value(SYMBOL, half) < 100_000_000:
        return sell_all(state)
    return [{"side": "sell", "symbol": SYMBOL,
             "qty": half, "max_slippage_bps": MAX_SLIPPAGE_BPS}]


def on_batch(state, batch):
    global leg_active, leg_building, leg_entry_seq, leg_peak, leg_tp_done
    global scalp_entry_seq
    bar = None
    for b in batch["bars"]:
        if b["symbol"] == SYMBOL:
            bar = b
            break
    if bar is None:
        return []
    close = float(int(bar["c"]))
    high = float(int(bar["h"]))
    low = float(int(bar["l"]))
    closes.append(close)
    leg_macd.step(close)
    scalp_macd.step(close)
    rsi.step(close)
    atr.step(high, low, close)
    if state.warming_up:
        return []

    holding = state.positions.get(SYMBOL)
    qty = holding.qty if holding is not None else 0
    sig = leg_signal(close)

    if qty > 0 and holding is not None:
        value = state.value(SYMBOL, qty)
        cost = holding.cost
        pnl_bps = (value - cost) / cost * 10000.0 if cost > 0 else 0.0
        if leg_active:
            if close > leg_peak:
                leg_peak = close
            held = state.seq - leg_entry_seq
            if leg_building:
                # A leg that converted a scalp position still owes its buy.
                leg_building = False
                return buy_all(state)
            if not leg_tp_done and pnl_bps >= LEG_TP_BPS:
                leg_tp_done = True
                return sell_half(state)
            if atr.value is not None and close <= leg_peak - LEG_TRAIL_ATR * atr.value:
                leg_active = False
                return sell_all(state)
            if pnl_bps <= LEG_HARD_BPS:
                leg_active = False
                return sell_all(state)
            if held >= LEG_MAX_HOLD:
                leg_active = False
                return sell_all(state)
            return []
        # Scalp position: bearish histogram cross, or max hold.
        held = state.seq - scalp_entry_seq
        if (scalp_macd.hist is not None and scalp_macd.prev_hist is not None
                and scalp_macd.prev_hist >= 0 > scalp_macd.hist and held >= SCALP_MIN_HOLD):
            return sell_all(state)
        if held >= SCALP_MAX_HOLD:
            return sell_all(state)
        if sig:
            # A leg signal converts the scalp position to a leg one.
            leg_active = True
            leg_building = True
            leg_entry_seq = state.seq
            leg_peak = close
            leg_tp_done = False
            return []
        return []

    # Flat: entries. The leg signal wins over a scalp entry.
    if sig:
        leg_active = True
        leg_building = False
        leg_entry_seq = state.seq
        leg_peak = close
        leg_tp_done = False
        return buy_all(state)
    hist = scalp_macd.hist
    prev_hist = scalp_macd.prev_hist
    if (hist is not None and prev_hist is not None and hist > prev_hist and hist > 0
            and rsi.value is not None and SCALP_RSI_LO <= rsi.value <= SCALP_RSI_HI
            and state.cash >= SCALP_SIZE_UNITS):
        scalp_entry_seq = state.seq
        return [{"side": "buy", "symbol": SYMBOL,
                 "notional_quote_units": SCALP_SIZE_UNITS,
                 "max_slippage_bps": MAX_SLIPPAGE_BPS}]
    return []


makefun_bars.run(on_batch)
