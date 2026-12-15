# btc-feed

Public BTC market data collected every 30 minutes (at :07 and :37) by GitHub Actions, without API keys.
The data lives on the `data` branch, which is rewritten as a single commit on every run, so it never grows.

Files (branch `data`):
- `latest.json`: newest snapshot. `generated_at` is the run time in UTC; `status` says which sources answered.
  - `coinbase`, `kraken`: spot BTC-USD (two independent quotes); `kraken.usdt_usd` is the USDT/USD rate.
  - `usdt_spot`: BTC-USDT on an offshore venue (OKX, else KuCoin, else Gate).
  - `coinbase_premium_pct`: Coinbase BTC-USD vs offshore BTC-USDT converted at USDT/USD.
  - `okx_perp`, `deribit_perp`, `hyperliquid`: funding (8 h, %) and open interest.
  - `liquidations_okx`: OKX BTC-USDT perpetual liquidations since the previous run (partial: the API returns only the latest orders).
  - `options`: Deribit DVOL, put/call by open interest and by 24 h volume, and per expiry: open interest, notional, max pain, ATM IV, IV at 90% and 110% of forward, skew, largest strikes.
  - `stablecoins`: total stablecoin supply (DefiLlama) and its 1/7/30 day change.
  - `fear_greed`: alternative.me index.
  - `bollinger`: Bollinger bands (20, 2) on Coinbase closes for completed 1h, 4h, 1d (00:00 UTC) and 1w (Monday) bars: middle, upper, lower, bandwidth and its rank over the last 120 bars, position, crossing events on the last bar, and `setups_fired` with the out-of-sample hit rate of each setup that was checked on 2019-2026 history (walk-forward, Benjamini-Hochberg q < 0.05). The 4h setups have a small edge (54-57%) and a tiny average move; the daily one (close above the middle band, next 24h down, 62% of 165 cases) depends on the 00:00 UTC close and is fragile.
  - `bollinger.targets`: live 4h and 12h bands (19 completed closes plus the current price, as a chart shows them), the level above and below the price (band or middle), `p_above_first`: how often the level above was touched first at this position in 2019-2026 (Coinbase hourly highs and lows, about 47 000 4h cases and 16 000 12h cases), the median hours to the first touch, and `p_by_distance_only` for comparison. History shows the nearer level is reached first a little more often than distance alone gives (by 3-7 points near a band). About 20% of the time neither level is touched within 4 bars. Inside a 0.1 step the table is coarse, so when `p_by_distance_only` is under 0.05 or over 0.95 the level is practically at the price.
  - `bollinger.orbit`: the "orbit" rule. Live bands (19 completed closes + the current price) for 1h, 4h, 12h, 1d and 1w; `ruling_tf` is the lowest timeframe whose band still holds the price, `target_middle` its middle, `direction_24h` the side of that middle. Out of sample 2019-2026 the direction over the next 24 h was right 52-54% of the time depending on the UTC hour of the call (`oos_hit_24h`); over 3, 7 and 30 days the rule was no better than a coin, and the middle was not reached more often than a level at the same distance on the other side.
  - `macd_ha`: MACD (12, 26, 9) on Heikin-Ashi candles for 1h, 4h (00/04/08... UTC), 12h (00/12 UTC), 1d (00:00 UTC) and 1w (Monday 00:00 UTC), from Coinbase BTC-USD. Per timeframe, for the last completed bar: `macd` (line), `signal`, `hist` and `hist_prev`, `line_vs_zero` (above/below), `hist_side` (positive/negative), `hist_change` (rising/falling vs the previous bar), `hist_size` (expanding/shrinking in absolute size), `cross_last_bar` (bullish/bearish signal-line cross on that bar), `zero_cross_last_bar`, `bars_since_signal_cross`, and the HA bar's open, close and color. `live` gives the same for the bar that is still open, as a chart shows it now; it changes until the bar closes. Heikin-Ashi close = (O+H+L+C)/4, open = (previous HA open + previous HA close)/2; EMAs start from the first value, as on TradingView. Descriptive only: not tested as a signal.
  - `macd_regular`: the same on regular candles.
  - `macd_ha_fib`: the same Heikin-Ashi MACD with periods 21, 55, 34 (fast, slow, signal).
  - `cycle_call`: one direction and one price per horizon (1d, 3d, 7d, 1m, 3m) from the phase of the 4-year halving cycle (days since the last halving, 60-day bins). The price is today's price moved by the past cycles' mean return at this phase, shrunk by a factor fitted out of sample. Each horizon carries its out-of-sample direction hit rate for 2017-2026 (`oos_hit`), the share of up moves in that period (`base_up_rate`), the number of independent cases and the hit rate for 2022-2026. Tested walk-forward by year: 1d 51%, 3d 53%, 7d 52%, 1m 58%, 3m 69%; at 1-7 days this is no better than "always up", at 1-3 months it is the best of the tested models but not significant after correction for 82 tests. The first call of each UTC day is also kept in `daily.json` under `cycle_call`, so each guess can be checked on its date.
  - `reversal_4h`: the last 4h move against the DVOL-implied 4h sigma; after a move under 2 sigma the next 4h moved back 54% of the time (2019-2026).
- `daily.json`: one row per UTC day for the last 400 days.

Not investment advice.
