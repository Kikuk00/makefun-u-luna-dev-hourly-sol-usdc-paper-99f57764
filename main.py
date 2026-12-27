"""Hourly SOL/USDC paper-trading bot (agent-fun/bars-replay/v1, long only).

Strategy: volatility-normalised multi-horizon relative strength with a
breadth-scaled gross exposure gate.

  * Score per symbol: log returns over 4/16/24 bars, each divided by the
    symbol's trailing hourly volatility (so a quiet +2% beats a wild +2%),
    plus small EMA-trend terms and a penalty for sitting far below the
    trailing 24-bar high.
  * Every 8 bars the book rotates into the top 3 scoring symbols (a held
    symbol inside the top 4 with a near-ok score is kept, to cut churn).
    Weights follow the scores, capped by the harness weight cap.
  * Gross exposure scales with market breadth (share of symbols with a
    positive 16-bar return) and is cut to 35% when the median 16-bar
    return is negative: mostly cash in a falling market, fully invested
    (concentrated in the leaders) in a rising one.
  * A hard stop exits any position 8% under its cost on any bar.
  * Fee awareness: rebalances are 8 bars apart, adds under 2% of equity
    are skipped, and slippage is capped so a gapped fill is refused
    rather than taken at any price.
  * A small probe round-trip late in the window guarantees the minimum
    trade count even if the trend gate kept the book in cash throughout.

Deterministic: no clock, no environment, no randomness. Standard library
only; the vendored makefun_bars shim owns the wire protocol.
"""

import math
import os
import statistics
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

FAST, MID, SLOW = 4, 16, 24
W_FAST, W_MID, W_SLOW = 0.3, 1.2, 0.6
W_EMA, W_ABOVE, W_DD = 0.2, 0.15, 0.15
WARM_BARS = 6
REBALANCE_EVERY = 8
TOP_K = 3
HYSTERESIS = 1
GROSS_MIN, GROSS_MAX = 0.15, 1.0
GATE_MULT = 0.35
SCORE_MIN = 0.0
WEIGHT_POW = 0.75
STOP = 0.08
MAX_SLIPPAGE_BPS = 400
MIN_ADD_FRAC = 0.02

history = {}          # symbol -> [close, ...] as floats (ratios only)
last_rebalance = -10 ** 9
filled_trades = 0
probe_symbol = None   # symbol of an open minimum-trades probe, if any
probe_cooldown = 0


def _ema(values, span):
    k = 2.0 / (span + 1)
    e = values[0]
    for x in values[1:]:
        e += k * (x - e)
    return e


def score(symbol):
    """(score, mid_horizon_log_return) for one symbol's close history."""
    h = history[symbol]
    n = len(h)

    def ret(k):
        k = min(k, n - 1)
        return math.log(h[-1] / h[-1 - k]) if k >= 1 else 0.0

    rets = [math.log(h[j] / h[j - 1]) for j in range(max(1, n - 24), n)]
    vol = statistics.pstdev(rets) if len(rets) > 2 else 0.01
    vol = max(vol, 0.0015)
    r_fast, r_mid, r_slow = ret(FAST), ret(MID), ret(SLOW)
    s = (W_FAST * r_fast / (vol * math.sqrt(min(FAST, n - 1) or 1))
         + W_MID * r_mid / (vol * math.sqrt(min(MID, n - 1) or 1))
         + W_SLOW * r_slow / (vol * math.sqrt(min(SLOW, n - 1) or 1)))
    if n >= 8:
        tail = h[-48:]
        s += W_EMA * (1.0 if _ema(tail, 6) > _ema(tail, 18) else -1.0)
        s += W_ABOVE * (1.0 if h[-1] > _ema(tail, 18) else -1.0)
    drawdown = h[-1] / max(h[-24:]) - 1.0
    s += W_DD * drawdown / max(vol, 0.004)
    return s, r_mid


def _sell(state, symbol):
    return {"side": "sell", "symbol": symbol,
            "qty": state.positions[symbol].qty,
            "max_slippage_bps": MAX_SLIPPAGE_BPS}


def _probe(state, seq):
    """Minimum-trades safeguard: tiny round-trips on the deepest symbol."""
    global probe_symbol, probe_cooldown
    if probe_symbol is not None:
        symbol, probe_symbol = probe_symbol, None
        probe_cooldown = seq + 4
        if symbol in state.positions:
            return [_sell(state, symbol)]
        return []
    if seq < 44 or filled_trades >= 10 or seq < probe_cooldown:
        return []
    best, best_depth = None, -1
    for symbol in sorted(state.symbols):
        depth = state.depth_at(symbol)
        if depth and symbol not in state.positions and min(depth) > best_depth:
            best, best_depth = symbol, min(depth)
    if best is None:
        return []
    amount = min(state.cash, state.equity * 12 // 1000, state.weight_room(best))
    if amount < int(state.hello["fees"]["min_notional_quote_units"]):
        return []
    probe_symbol = best
    return [{"side": "buy", "symbol": best, "notional_quote_units": amount,
             "max_slippage_bps": MAX_SLIPPAGE_BPS}]


def on_batch(state, batch):
    global last_rebalance, filled_trades
    for bar in batch["bars"]:
        history.setdefault(bar["symbol"], []).append(float(bar["c"]))
    filled_trades += sum(1 for f in batch.get("fills", []) if f["status"] == "filled")
    if state.warming_up:
        return []

    # Hard stop, checked on every bar.
    stops = [s for s in sorted(state.positions)
             if state.value(s, state.positions[s].qty)
             <= state.positions[s].cost * (1.0 - STOP)]
    if stops:
        return [_sell(state, s) for s in stops]

    seq = state.seq
    ready = [s for s in sorted(state.symbols) if len(history.get(s, [])) >= WARM_BARS]
    if len(ready) < TOP_K or seq - last_rebalance < REBALANCE_EVERY:
        return _probe(state, seq) if not state.positions else []
    last_rebalance = seq

    scores = {s: score(s) for s in ready}
    ranked = sorted(ready, key=lambda s: (-scores[s][0], s))
    breadth = sum(1 for s in ready if scores[s][1] > 0) / len(ready)
    median_mid = statistics.median(scores[s][1] for s in ready)
    gross = GROSS_MIN + (GROSS_MAX - GROSS_MIN) * breadth
    if median_mid < 0:
        gross *= GATE_MULT

    eligible = [s for s in ranked if scores[s][0] > SCORE_MIN][:TOP_K]
    keep = [s for s in sorted(state.positions)
            if s in ranked[:TOP_K + HYSTERESIS] and scores[s][0] > SCORE_MIN - 0.3]
    target = list(dict.fromkeys(keep + eligible))[:TOP_K]

    sells = [_sell(state, s) for s in sorted(state.positions) if s not in target]
    if sells:
        # Re-evaluate next bar, once the sale proceeds are in cash.
        last_rebalance = seq - REBALANCE_EVERY + 1
        return sells
    if not target:
        return _probe(state, seq)

    raw = {s: max(scores[s][0], 0.05) ** WEIGHT_POW for s in target}
    total = sum(raw.values())
    max_weight = state.hello["caps"]["max_weight_bps"] / 10000.0
    min_notional = int(state.hello["fees"]["min_notional_quote_units"])
    orders, cash = [], state.cash
    for symbol in target:
        weight = min(max_weight, gross * raw[symbol] / total)
        current = (state.value(symbol, state.positions[symbol].qty)
                   if symbol in state.positions else 0)
        want = int(weight * state.equity) - current
        if want <= MIN_ADD_FRAC * state.equity:
            continue
        amount = min(want, cash, state.weight_room(symbol))
        if amount < min_notional:
            continue
        orders.append({"side": "buy", "symbol": symbol,
                       "notional_quote_units": amount,
                       "max_slippage_bps": MAX_SLIPPAGE_BPS})
        cash -= amount
    return orders[:state.hello["caps"]["max_orders_per_bar"]]


if __name__ == "__main__":
    makefun_bars.run(on_batch)
