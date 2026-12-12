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
- `daily.json`: one row per UTC day for the last 400 days.

Not investment advice.
