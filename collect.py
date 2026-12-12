#!/usr/bin/env python3
"""Collect public BTC market data (no API keys) into compact JSON files.

Writes into OUT_DIR:
  latest.json  - the newest snapshot, with per-source status
  daily.json   - one row per UTC day (last 400 days), updated in place
  state.json   - small bookkeeping (last liquidation timestamp per source)
"""
import json
import math
import os
import sys
import time
import urllib.request
from datetime import datetime, timezone

UA = {"User-Agent": "btc-feed/1.0 (+github actions)", "Accept": "application/json"}
OUT = sys.argv[1] if len(sys.argv) > 1 else "out"
KEEP_DAYS = 400
NOW = datetime.now(timezone.utc)
NOW_MS = int(NOW.timestamp() * 1000)
TODAY = NOW.strftime("%Y-%m-%d")
status = {}


def get(url, data=None, timeout=20):
    body = None
    headers = dict(UA)
    if data is not None:
        body = json.dumps(data).encode()
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=body, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode())


def run(name, fn):
    t0 = time.time()
    try:
        val = fn()
        status[name] = {"ok": True, "ms": int((time.time() - t0) * 1000)}
        return val
    except Exception as e:  # keep going on any single failure
        status[name] = {"ok": False, "error": f"{type(e).__name__}: {str(e)[:160]}"}
        return None


def f(x):
    try:
        v = float(x)
        return v if math.isfinite(v) else None
    except (TypeError, ValueError):
        return None


def iso_ms(ms):
    return datetime.fromtimestamp(ms / 1000, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def load(path, default):
    try:
        with open(path) as fh:
            return json.load(fh)
    except Exception:
        return default


# ---------- spot prices ----------
def coinbase():
    t = get("https://api.exchange.coinbase.com/products/BTC-USD/ticker")
    return {"price": f(t["price"]), "bid": f(t.get("bid")), "ask": f(t.get("ask")),
            "time": t.get("time"), "volume_btc_24h": f(t.get("volume"))}


def kraken():
    t = get("https://api.kraken.com/0/public/Ticker?pair=XBTUSD,USDTUSD")
    if t.get("error"):
        raise RuntimeError(",".join(t["error"]))
    res = t["result"]
    btc = next(v for k, v in res.items() if "XBT" in k)
    usdt = next(v for k, v in res.items() if "USDT" in k)
    return {"price": f(btc["c"][0]), "bid": f(btc["b"][0]), "ask": f(btc["a"][0]),
            "volume_btc_24h": f(btc["v"][1]), "usdt_usd": f(usdt["c"][0])}


def usdt_spot():
    """BTC/USDT on an offshore venue, for the Coinbase premium."""
    errs = []
    for name, url, pick in [
        ("okx", "https://www.okx.com/api/v5/market/ticker?instId=BTC-USDT",
         lambda j: j["data"][0]["last"]),
        ("kucoin", "https://api.kucoin.com/api/v1/market/orderbook/level1?symbol=BTC-USDT",
         lambda j: j["data"]["price"]),
        ("gate", "https://api.gateio.ws/api/v4/spot/tickers?currency_pair=BTC_USDT",
         lambda j: j[0]["last"]),
    ]:
        try:
            p = f(pick(get(url)))
            if p:
                return {"venue": name, "price": p}
        except Exception as e:
            errs.append(f"{name}: {type(e).__name__}")
    raise RuntimeError("; ".join(errs))


# ---------- perpetuals ----------
def okx_perp():
    fr = get("https://www.okx.com/api/v5/public/funding-rate?instId=BTC-USDT-SWAP")["data"][0]
    oi = get("https://www.okx.com/api/v5/public/open-interest?instType=SWAP&instId=BTC-USDT-SWAP")["data"][0]
    return {"funding_rate_8h_pct": round(f(fr["fundingRate"]) * 100, 6),
            "next_funding_time": iso_ms(int(fr["fundingTime"])),
            "open_interest_btc": round(f(oi.get("oiCcy")), 2), "open_interest_usd": round(f(oi.get("oiUsd")))}


def deribit_perp():
    j = get("https://www.deribit.com/api/v2/public/get_book_summary_by_instrument?instrument_name=BTC-PERPETUAL")
    r = j["result"][0]
    return {"mark_price": f(r.get("mark_price")),
            "funding_8h_pct": round(f(r.get("funding_8h")) * 100, 6) if f(r.get("funding_8h")) is not None else None,
            "open_interest_usd": f(r.get("open_interest"))}


def hyperliquid():
    meta, ctxs = get("https://api.hyperliquid.xyz/info", {"type": "metaAndAssetCtxs"})
    i = next(k for k, a in enumerate(meta["universe"]) if a["name"] == "BTC")
    c = ctxs[i]
    mark = f(c["markPx"])
    oi = f(c["openInterest"])
    return {"mark_price": mark, "funding_1h_pct": round(f(c["funding"]) * 100, 6),
            "funding_8h_pct": round(f(c["funding"]) * 800, 6),
            "open_interest_btc": oi, "open_interest_usd": round(oi * mark, 0) if oi and mark else None}


def okx_liquidations(state):
    """Filled liquidations on OKX BTC-USDT perpetual since the last run."""
    j = get("https://www.okx.com/api/v5/public/liquidation-orders?instType=SWAP&uly=BTC-USDT&state=filled&limit=100")
    details = []
    for blk in j.get("data", []):
        details.extend(blk.get("details", []))
    last = int(state.get("okx_liq_last_ts", 0))
    ct_val = 0.01  # BTC per contract on BTC-USDT-SWAP
    # first run: only set the marker, so old orders are not counted as today's
    new = [d for d in details if int(d["ts"]) > last] if last else []
    longs = shorts = 0.0
    for d in new:
        usd = f(d["sz"]) * ct_val * f(d["bkPx"])
        # side "sell" closes a long (long liquidated); "buy" closes a short
        if d.get("posSide") == "long" or (d.get("posSide") in (None, "", "net") and d.get("side") == "sell"):
            longs += usd
        else:
            shorts += usd
    if details:
        state["okx_liq_last_ts"] = max(int(d["ts"]) for d in details)
    return {"since_last_run_long_usd": round(longs), "since_last_run_short_usd": round(shorts),
            "orders_seen": len(new), "window_note": "API returns only the latest ~100 orders; totals undercount in busy hours"}


# ---------- options (Deribit) ----------
MONTHS = {m: i + 1 for i, m in enumerate("JAN FEB MAR APR MAY JUN JUL AUG SEP OCT NOV DEC".split())}


def parse_exp(code):
    d, mon, y = int(code[:-5]), MONTHS[code[-5:-2]], 2000 + int(code[-2:])
    return datetime(y, mon, d, 8, 0, tzinfo=timezone.utc)


def interp_iv(points, x):
    """points: list of (moneyness, iv) sorted; linear interpolation, None outside range."""
    pts = sorted(points)
    for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
        if x0 <= x <= x1:
            return y0 + (y1 - y0) * (x - x0) / (x1 - x0) if x1 > x0 else y0
    return None


def deribit_options():
    idx = f(get("https://www.deribit.com/api/v2/public/get_index_price?index_name=btc_usd")["result"]["index_price"])
    rows = get("https://www.deribit.com/api/v2/public/get_book_summary_by_currency?currency=BTC&kind=option")["result"]
    exps = {}
    tot = {"call_oi": 0.0, "put_oi": 0.0, "call_vol": 0.0, "put_vol": 0.0}
    for r in rows:
        try:
            _, ecode, strike, cp = r["instrument_name"].split("-")
        except ValueError:
            continue
        k = float(strike)
        oi = f(r.get("open_interest")) or 0.0
        vol = f(r.get("volume")) or 0.0
        e = exps.setdefault(ecode, {"strikes": {}, "call_oi": 0.0, "put_oi": 0.0, "under": None, "ivs_c": [], "ivs_p": []})
        e["under"] = f(r.get("underlying_price")) or e["under"]
        s = e["strikes"].setdefault(k, [0.0, 0.0])
        iv = f(r.get("mark_iv"))
        if cp == "C":
            s[0] += oi; e["call_oi"] += oi; tot["call_oi"] += oi; tot["call_vol"] += vol
            if iv: e["ivs_c"].append(k)
        else:
            s[1] += oi; e["put_oi"] += oi; tot["put_oi"] += oi; tot["put_vol"] += vol
            if iv: e["ivs_p"].append(k)
        e.setdefault("iv", {}).setdefault(cp, []).append((k, iv))
    out = []
    for code, e in exps.items():
        exp = parse_exp(code)
        days = (exp - NOW).total_seconds() / 86400
        if days <= 0:
            continue
        strikes = sorted(e["strikes"])
        best, pain_min = None, None
        for S in strikes:
            pain = sum(c * max(0.0, S - K) + p * max(0.0, K - S) for K, (c, p) in e["strikes"].items())
            if pain_min is None or pain < pain_min:
                best, pain_min = S, pain
        F = e["under"] or idx
        # OTM smile: puts below forward, calls above
        smile = [(K / F, iv) for K, iv in e["iv"].get("P", []) if iv and K <= F] + \
                [(K / F, iv) for K, iv in e["iv"].get("C", []) if iv and K >= F]
        atm = interp_iv(smile, 1.0)
        p90 = interp_iv(smile, 0.9)
        c110 = interp_iv(smile, 1.1)
        top_c = max(e["strikes"].items(), key=lambda kv: kv[1][0])
        top_p = max(e["strikes"].items(), key=lambda kv: kv[1][1])
        out.append({
            "expiry": code, "expiry_utc": exp.strftime("%Y-%m-%dT%H:%M:%SZ"), "days": round(days, 2),
            "call_oi_btc": round(e["call_oi"], 1), "put_oi_btc": round(e["put_oi"], 1),
            "notional_usd": round((e["call_oi"] + e["put_oi"]) * idx),
            "put_call_oi": round(e["put_oi"] / e["call_oi"], 3) if e["call_oi"] else None,
            "max_pain": best, "forward": F,
            "iv_atm": round(atm, 2) if atm else None,
            "iv_put_90pct": round(p90, 2) if p90 else None,
            "iv_call_110pct": round(c110, 2) if c110 else None,
            "skew_put_minus_call": round(p90 - c110, 2) if p90 and c110 else None,
            "top_call_strike": top_c[0], "top_call_oi_btc": round(top_c[1][0], 1),
            "top_put_strike": top_p[0], "top_put_oi_btc": round(top_p[1][1], 1),
        })
    out.sort(key=lambda x: x["days"])

    def near(target):
        total = sum(x["notional_usd"] for x in out) or 1
        # only liquid expiries (at least 3% of all options notional)
        cands = [x for x in out if x["skew_put_minus_call"] is not None and x["notional_usd"] >= 0.03 * total]
        return min(cands, key=lambda x: abs(x["days"] - target))["expiry"] if cands else None

    dv = get("https://www.deribit.com/api/v2/public/get_volatility_index_data?currency=BTC&resolution=3600"
             f"&start_timestamp={NOW_MS - 6 * 3600 * 1000}&end_timestamp={NOW_MS}")["result"]["data"]
    dvol = f(dv[-1][4]) if dv else None
    dvol_ts = iso_ms(dv[-1][0]) if dv else None
    largest = max(out, key=lambda x: x["notional_usd"]) if out else None
    return {
        "index_price": idx, "dvol": dvol, "dvol_time": dvol_ts,
        "total_call_oi_btc": round(tot["call_oi"], 1), "total_put_oi_btc": round(tot["put_oi"], 1),
        "put_call_oi": round(tot["put_oi"] / tot["call_oi"], 3) if tot["call_oi"] else None,
        "put_call_volume_24h": round(tot["put_vol"] / tot["call_vol"], 3) if tot["call_vol"] else None,
        "total_notional_usd": round((tot["call_oi"] + tot["put_oi"]) * idx),
        "skew_expiry_7d": near(7), "skew_expiry_30d": near(30),
        "largest_expiry": largest["expiry"] if largest else None,
        "expiries": out,
    }


# ---------- stablecoins, sentiment ----------
def stablecoins():
    ch = get("https://stablecoins.llama.fi/stablecoincharts/all")
    def tot(row):
        return f(row.get("totalCirculatingUSD", {}).get("peggedUSD"))
    last = ch[-1]
    def ago(n):
        return tot(ch[-1 - n]) if len(ch) > n else None
    t0 = tot(last)
    res = {"date": datetime.fromtimestamp(int(last["date"]), timezone.utc).strftime("%Y-%m-%d"),
           "total_usd": round(t0) if t0 else None}
    for n in (1, 7, 30):
        a = ago(n)
        res[f"change_{n}d_usd"] = round(t0 - a) if t0 and a else None
    return res


def fear_greed():
    d = get("https://api.alternative.me/fng/?limit=1")["data"][0]
    return {"value": int(d["value"]), "label": d["value_classification"],
            "time": iso_ms(int(d["timestamp"]) * 1000)}


# ---------- main ----------
def main():
    os.makedirs(OUT, exist_ok=True)
    state = load(os.path.join(OUT, "state.json"), {})
    snap = {"generated_at": NOW.strftime("%Y-%m-%dT%H:%M:%SZ"), "schema": 1}
    snap["coinbase"] = run("coinbase", coinbase)
    snap["kraken"] = run("kraken", kraken)
    snap["usdt_spot"] = run("usdt_spot", usdt_spot)
    snap["okx_perp"] = run("okx_perp", okx_perp)
    snap["deribit_perp"] = run("deribit_perp", deribit_perp)
    snap["hyperliquid"] = run("hyperliquid", hyperliquid)
    snap["liquidations_okx"] = run("liquidations_okx", lambda: okx_liquidations(state))
    snap["options"] = run("deribit_options", deribit_options)
    snap["stablecoins"] = run("stablecoins", stablecoins)
    snap["fear_greed"] = run("fear_greed", fear_greed)

    cb, kr, us = snap["coinbase"], snap["kraken"], snap["usdt_spot"]
    prem = None
    if cb and kr and us and kr.get("usdt_usd"):
        prem = round((cb["price"] / (us["price"] * kr["usdt_usd"]) - 1) * 100, 4)
    snap["coinbase_premium_pct"] = prem
    snap["coinbase_premium_note"] = "Coinbase BTC-USD vs offshore BTC-USDT x Kraken USDT/USD"
    if cb and kr:
        snap["price_gap_coinbase_kraken_pct"] = round((cb["price"] / kr["price"] - 1) * 100, 4)
    snap["status"] = status

    # daily rows
    daily = load(os.path.join(OUT, "daily.json"), {"rows": {}})
    rows = daily.setdefault("rows", {})
    row = rows.setdefault(TODAY, {})
    def put(key, val):
        if val is not None:
            row[key] = val
    put("price_coinbase", cb and cb["price"])
    put("price_kraken", kr and kr["price"])
    if prem is not None:
        row["premium_sum"] = row.get("premium_sum", 0) + prem
        row["premium_n"] = row.get("premium_n", 0) + 1
        row["coinbase_premium_avg_pct"] = round(row["premium_sum"] / row["premium_n"], 4)
    o = snap["okx_perp"]; put("funding_okx_8h_pct", o and o["funding_rate_8h_pct"]); put("oi_okx_usd", o and o["open_interest_usd"])
    h = snap["hyperliquid"]; put("funding_hl_8h_pct", h and h["funding_8h_pct"]); put("oi_hl_usd", h and h["open_interest_usd"])
    d = snap["deribit_perp"]; put("funding_deribit_8h_pct", d and d["funding_8h_pct"]); put("oi_deribit_perp_usd", d and d["open_interest_usd"])
    op = snap["options"]
    if op:
        put("dvol", op["dvol"]); put("put_call_oi", op["put_call_oi"]); put("options_notional_usd", op["total_notional_usd"])
        e30 = next((x for x in op["expiries"] if x["expiry"] == op["skew_expiry_30d"]), None)
        put("skew_30d", e30 and e30["skew_put_minus_call"])
    lq = snap["liquidations_okx"]
    if lq:
        row["liq_okx_long_usd"] = row.get("liq_okx_long_usd", 0) + lq["since_last_run_long_usd"]
        row["liq_okx_short_usd"] = row.get("liq_okx_short_usd", 0) + lq["since_last_run_short_usd"]
    st = snap["stablecoins"]; put("stablecoins_total_usd", st and st["total_usd"])
    fg = snap["fear_greed"]; put("fear_greed", fg and fg["value"])
    row["updated_at"] = snap["generated_at"]
    for k in sorted(rows)[:-KEEP_DAYS]:
        del rows[k]
    daily["note"] = "One row per UTC day; values are the latest seen that day, liquidations and premium accumulate over the day."
    daily["updated_at"] = snap["generated_at"]

    with open(os.path.join(OUT, "latest.json"), "w") as fh:
        json.dump(snap, fh, ensure_ascii=False, indent=1)
    with open(os.path.join(OUT, "daily.json"), "w") as fh:
        json.dump(daily, fh, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    with open(os.path.join(OUT, "state.json"), "w") as fh:
        json.dump(state, fh)
    ok = sum(1 for s in status.values() if s["ok"])
    print(f"{ok}/{len(status)} sources ok")
    for k, s in status.items():
        print(k, s)
    if ok == 0:
        sys.exit(1)


if __name__ == "__main__":
    main()
