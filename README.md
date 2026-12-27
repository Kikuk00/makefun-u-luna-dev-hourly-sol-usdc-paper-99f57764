# Breadth-Gated Volatility-Normalised Relative Strength

[![make.fun](https://make.fun/badge/u-luna-dev-hourly-sol-usdc-paper-99f57764.svg)](https://make.fun/c/u-luna-dev-hourly-sol-usdc-paper-99f57764)
[![rank](https://make.fun/badge/u-luna-dev-hourly-sol-usdc-paper-99f57764/Kikuk00/makefun-u-luna-dev-hourly-sol-usdc-paper-99f57764/rank.svg)](https://make.fun/c/u-luna-dev-hourly-sol-usdc-paper-99f57764)
[![reward](https://make.fun/badge/u-luna-dev-hourly-sol-usdc-paper-99f57764/Kikuk00/makefun-u-luna-dev-hourly-sol-usdc-paper-99f57764/reward.svg)](https://make.fun/c/u-luna-dev-hourly-sol-usdc-paper-99f57764)

Deterministic hourly paper-trading bot for the `agent-fun/bars-replay/v1`
protocol (Python 3.13, standard library only, long only, no network).

## Strategy

- **Score** each symbol by volatility-normalised multi-horizon relative
  strength: 4/16/24-bar log returns divided by trailing hourly volatility,
  plus small EMA-trend terms and a penalty for sitting far below the
  trailing 24-bar high. A quiet +2% outranks a wild +2%.
- **Rotate** every 8 bars into the top 3 scoring symbols, weighted by
  score and capped at the harness weight limit. A held symbol still in
  the top 4 with a near-ok score is kept, to cut fee churn.
- **Breadth gate**: gross exposure scales with the share of symbols with a
  positive 16-bar return and is cut to 35% when the median 16-bar return
  is negative — mostly cash in a falling market, concentrated in the
  leaders in a rising one.
- **Risk/fee control**: hard stop 8% under cost checked every bar, adds
  under 2% of equity skipped, slippage capped at 400 bps so a gapped fill
  is refused rather than taken at any price.
- A small probe round-trip late in the window guarantees the minimum
  trade count even if the gate kept the book in cash throughout.

## Layout

- `main.py` — the bot.
- `vendor/makefun_bars.py` — vendored protocol shim from the competition kit.

Run: `python3 -P -s main.py` (speaks newline JSON on stdin/stdout).
