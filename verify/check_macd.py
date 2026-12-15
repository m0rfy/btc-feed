"""Temporary check: 4h and 1d Heikin-Ashi MACD from Coinbase candles with pandas, against collect.py's macd_ha."""
import json, sys, urllib.request
from datetime import datetime, timezone, timedelta
import pandas as pd
UA = {"User-Agent": "btc-feed-verify/1.0"}
def get(url):
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=20) as r:
        return json.loads(r.read().decode())
def fetch(gran, pages):
    rows, end = {}, datetime.now(timezone.utc)
    for _ in range(pages):
        st = end - timedelta(seconds=gran * 299)
        for c in get("https://api.exchange.coinbase.com/products/BTC-USD/candles?granularity=%d&start=%s&end=%s"
                     % (gran, st.strftime("%Y-%m-%dT%H:%M:%SZ"), end.strftime("%Y-%m-%dT%H:%M:%SZ"))):
            rows[c[0]] = {"l": c[1], "h": c[2], "o": c[3], "c": c[4]}
        end = st
    df = pd.DataFrame.from_dict(rows, orient="index").sort_index()
    df.index = pd.to_datetime(df.index, unit="s", utc=True); return df
def ha_macd(df, SF, SS, SG):
    hc = (df.o + df.h + df.l + df.c) / 4
    ho = [(df.o.iloc[0] + df.c.iloc[0]) / 2]
    for i in range(1, len(df)): ho.append((ho[-1] + hc.iloc[i - 1]) / 2)
    m = hc.ewm(span=SF, adjust=False).mean() - hc.ewm(span=SS, adjust=False).mean()
    s = m.ewm(span=SG, adjust=False).mean()
    return pd.DataFrame({"ha_open": ho, "ha_close": hc, "macd": m, "signal": s, "hist": m - s})
h1 = fetch(3600, 3)
h4 = h1.resample("4h").agg({"o": "first", "h": "max", "l": "min", "c": "last"}).dropna().iloc[1:]
d1 = fetch(86400, 3)
d1 = fetch(86400, 6)
for key, ps in (("macd_ha", (12, 26, 9)), ("macd_ha_fib", (21, 55, 34))):
  mine = json.load(open(sys.argv[1]))[key]
  print("=====", key, ps)
  for tf, df in (("4h", h4), ("1d", d1)):
    r = ha_macd(df, *ps); k = pd.Timestamp(mine[tf]["bar_start_utc"]); row = r.loc[k]
    print(tf, k, "collect:", {x: mine[tf][x] for x in ("bar_open", "bar_close", "macd", "signal", "hist")})
    print(tf, k, "pandas: ", {x: round(float(row[x]), 2) for x in ("ha_open", "ha_close", "macd", "signal", "hist")})
    print(r.tail(4).round(2).to_string())
