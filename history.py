#!/usr/bin/env python3
"""One-off: download free public history for research into OUT_DIR (run manually)."""
import csv, json, os, sys, time, urllib.request
from datetime import datetime, timezone, timedelta

UA = {"User-Agent": "btc-feed/1.0 (+github actions)", "Accept": "application/json"}
OUT = sys.argv[1] if len(sys.argv) > 1 else "hist"
os.makedirs(OUT, exist_ok=True)
NOW = datetime.now(timezone.utc)
log = {}


def get(url, data=None, timeout=30, raw=False):
    headers = dict(UA)
    body = None
    if data is not None:
        body = json.dumps(data).encode(); headers["Content-Type"] = "application/json"
    for attempt in range(4):
        try:
            req = urllib.request.Request(url, data=body, headers=headers)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                txt = r.read().decode("utf-8", "replace")
                return txt if raw else json.loads(txt)
        except Exception as e:
            if attempt == 3:
                raise
            time.sleep(2 + attempt * 3)


def step(name, fn):
    t0 = time.time()
    try:
        n = fn()
        log[name] = {"ok": True, "rows": n, "sec": round(time.time() - t0, 1)}
    except Exception as e:
        log[name] = {"ok": False, "error": f"{type(e).__name__}: {str(e)[:200]}"}
    print(name, log[name], flush=True)


def ms(dt):
    return int(dt.timestamp() * 1000)


def coinbase_hourly():
    rows = {}
    start = datetime(2017, 1, 1, tzinfo=timezone.utc)
    while start < NOW:
        end = min(start + timedelta(hours=300), NOW)
        url = ("https://api.exchange.coinbase.com/products/BTC-USD/candles?granularity=3600"
               f"&start={start.strftime('%Y-%m-%dT%H:%M:%SZ')}&end={end.strftime('%Y-%m-%dT%H:%M:%SZ')}")
        for c in get(url):
            rows[int(c[0])] = c
        start = end
        time.sleep(0.12)
    with open(f"{OUT}/coinbase_1h.csv", "w", newline="") as fh:
        w = csv.writer(fh); w.writerow(["ts", "low", "high", "open", "close", "volume"])
        for k in sorted(rows):
            w.writerow(rows[k])
    return len(rows)


def deribit_funding():
    rows = {}
    start = datetime(2019, 5, 1, tzinfo=timezone.utc)
    while start < NOW:
        end = min(start + timedelta(days=30), NOW)
        j = get("https://www.deribit.com/api/v2/public/get_funding_rate_history?instrument_name=BTC-PERPETUAL"
                f"&start_timestamp={ms(start)}&end_timestamp={ms(end)}")
        for r in j.get("result", []):
            rows[r["timestamp"]] = (r["timestamp"], r.get("interest_1h"), r.get("interest_8h"), r.get("index_price"))
        start = end
        time.sleep(0.12)
    with open(f"{OUT}/deribit_funding_1h.csv", "w", newline="") as fh:
        w = csv.writer(fh); w.writerow(["ts_ms", "interest_1h", "interest_8h", "index_price"])
        for k in sorted(rows):
            w.writerow(rows[k])
    return len(rows)


def deribit_dvol():
    rows = {}
    start = datetime(2021, 3, 1, tzinfo=timezone.utc)
    while start < NOW:
        end = min(start + timedelta(days=400), NOW)
        j = get("https://www.deribit.com/api/v2/public/get_volatility_index_data?currency=BTC&resolution=3600"
                f"&start_timestamp={ms(start)}&end_timestamp={ms(min(start + timedelta(days=40), NOW))}")
        for r in j["result"]["data"]:
            rows[r[0]] = r
        start = start + timedelta(days=40)
        time.sleep(0.12)
    with open(f"{OUT}/deribit_dvol_1h.csv", "w", newline="") as fh:
        w = csv.writer(fh); w.writerow(["ts_ms", "open", "high", "low", "close"])
        for k in sorted(rows):
            w.writerow(rows[k])
    return len(rows)


def hyperliquid_funding():
    rows = {}
    start = ms(datetime(2023, 5, 1, tzinfo=timezone.utc))
    while start < ms(NOW):
        j = get("https://api.hyperliquid.xyz/info", {"type": "fundingHistory", "coin": "BTC", "startTime": start})
        if not j:
            break
        for r in j:
            rows[r["time"]] = (r["time"], r["fundingRate"], r.get("premium"))
        nxt = max(r["time"] for r in j) + 1
        if nxt <= start:
            break
        start = nxt
        time.sleep(0.2)
    with open(f"{OUT}/hyperliquid_funding_1h.csv", "w", newline="") as fh:
        w = csv.writer(fh); w.writerow(["ts_ms", "funding_1h", "premium"])
        for k in sorted(rows):
            w.writerow(rows[k])
    return len(rows)


def bitmex_funding():
    rows = {}
    start = datetime(2016, 5, 1, tzinfo=timezone.utc)
    while start < NOW:
        j = get(f"https://www.bitmex.com/api/v1/funding?symbol=XBTUSD&count=500&reverse=false&startTime={start.strftime('%Y-%m-%dT%H:%M:%S.000Z')}")
        if not j:
            break
        for r in j:
            rows[r["timestamp"]] = (r["timestamp"], r.get("fundingRate"))
        last = datetime.strptime(j[-1]["timestamp"][:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
        if last + timedelta(seconds=1) <= start:
            break
        start = last + timedelta(seconds=1)
        time.sleep(1.1)
    with open(f"{OUT}/bitmex_funding_8h.csv", "w", newline="") as fh:
        w = csv.writer(fh); w.writerow(["timestamp", "funding_rate"])
        for k in sorted(rows):
            w.writerow(rows[k])
    return len(rows)


def fear_greed():
    j = get("https://api.alternative.me/fng/?limit=0&format=json")
    with open(f"{OUT}/fear_greed.json", "w") as fh:
        json.dump(j["data"], fh)
    return len(j["data"])


def okx_rubik():
    n = 0
    for name, url in [
        ("okx_oi_vol_1d", "https://www.okx.com/api/v5/rubik/stat/contracts/open-interest-volume?ccy=BTC&period=1D"),
        ("okx_ls_ratio_1d", "https://www.okx.com/api/v5/rubik/stat/contracts/long-short-account-ratio?ccy=BTC&period=1D"),
        ("okx_taker_1d", "https://www.okx.com/api/v5/rubik/stat/taker-volume?ccy=BTC&instType=CONTRACTS&period=1D"),
    ]:
        j = get(url)
        with open(f"{OUT}/{name}.json", "w") as fh:
            json.dump(j.get("data", []), fh)
        n += len(j.get("data", []))
    return n


def fomc_pages():
    n = 0
    pages = {"current": "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm"}
    for y in range(2017, 2021):
        pages[str(y)] = f"https://www.federalreserve.gov/monetarypolicy/fomchistorical{y}.htm"
    os.makedirs(f"{OUT}/fomc", exist_ok=True)
    for k, u in pages.items():
        try:
            txt = get(u, raw=True)
            with open(f"{OUT}/fomc/{k}.htm", "w") as fh:
                fh.write(txt)
            n += 1
        except Exception:
            pass
        time.sleep(0.5)
    return n


for name, fn in [("coinbase_hourly", coinbase_hourly), ("deribit_funding", deribit_funding),
                 ("deribit_dvol", deribit_dvol), ("hyperliquid_funding", hyperliquid_funding),
                 ("bitmex_funding", bitmex_funding), ("fear_greed", fear_greed),
                 ("okx_rubik", okx_rubik), ("fomc_pages", fomc_pages)]:
    step(name, fn)
with open(f"{OUT}/_log.json", "w") as fh:
    json.dump({"generated_at": NOW.strftime("%Y-%m-%dT%H:%M:%SZ"), "steps": log}, fh, indent=1)
