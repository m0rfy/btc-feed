# btc-feed

Public BTC market data collected every 15 minutes by GitHub Actions, without API keys.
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
  - `reversal_4h`: the last 4h move against the DVOL-implied 4h sigma; after a move under 2 sigma the next 4h moved back 54% of the time (2019-2026).
- `daily.json`: one row per UTC day for the last 400 days.

Not investment advice.
