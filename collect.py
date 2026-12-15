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
from datetime import datetime, timezone, timedelta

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


# ---------- Bollinger bands (20, 2) on Coinbase candles + setups checked out of sample ----------
# Out-of-sample hit rates (walk-forward 2019-2026, Benjamini-Hochberg q < 0.05), see research notes.
BB_SETUPS = {
    "1h_mid_down": ("1h close crossed below the middle band", "up", 4, 0.546, 3707),
    "1h_lower_break": ("1h close broke below the lower band", "up", 4, 0.557, 1876),
    "1h_lower_reentry": ("1h close came back inside from below", "up", 4, 0.548, 1895),
    "1h_squeeze_break_down": ("1h squeeze, then break below the lower band", "up", 4, 0.566, 641),
    "4h_mid_down": ("4h close crossed below the middle band", "up", 4, 0.560, 985),
    "all_tf_above_1h_mid_up": ("1h crossed above the middle, 4h, 1d and 1w above the middle", "down", 4, 0.552, 829),
    "all_tf_below_1h_mid_down": ("1h crossed below the middle, 4h, 1d and 1w below the middle", "up", 4, 0.565, 545),
    "4h_mid_up_1d_above": ("4h crossed above the middle while 1d is above the middle", "down", 4, 0.555, 438),
    "1d_mid_up": ("daily close (00:00 UTC) crossed above the middle band", "down", 24, 0.618, 165),
}


def candles(gran, pages=1):
    rows = {}
    end = NOW
    for _ in range(pages):
        start = end - timedelta(seconds=gran * 299)
        url = ("https://api.exchange.coinbase.com/products/BTC-USD/candles?granularity=%d&start=%s&end=%s"
               % (gran, start.strftime("%Y-%m-%dT%H:%M:%SZ"), end.strftime("%Y-%m-%dT%H:%M:%SZ")))
        for c in get(url):
            rows[int(c[0])] = float(c[4])
        end = start
    return sorted(rows.items())  # (start_ts, close)


def bb_series(closes):
    out = []
    for i in range(len(closes)):
        if i < 19:
            out.append(None); continue
        w = closes[i - 19:i + 1]
        m = sum(w) / 20
        sd = (sum((x - m) ** 2 for x in w) / 20) ** 0.5
        out.append((m, m + 2 * sd, m - 2 * sd, 4 * sd / m))
    return out


def bb_block(series):
    closes = [c for _, c in series]
    b = bb_series(closes)
    c, (m, up, lo, bw) = closes[-1], b[-1]
    pc, (pm, pup, plo, _) = closes[-2], b[-2]
    bws = [x[3] for x in b[-120:] if x]
    pos = ("above upper" if c > up else "below lower" if c < lo else
           "upper half" if c >= m else "lower half")
    ev = []
    if c > up and pc <= pup: ev.append("upper_break")
    if c < lo and pc >= plo: ev.append("lower_break")
    if c > m and pc <= pm: ev.append("mid_up")
    if c < m and pc >= pm: ev.append("mid_down")
    if c < up and pc >= pup: ev.append("upper_reentry")
    if c > lo and pc <= plo: ev.append("lower_reentry")
    pct = sum(1 for x in bws if x < bw) / len(bws) if bws else None
    recent_bw = [x[3] for x in b[-6:-1] if x]
    squeeze = False
    if len(bws) >= 60:
        q10 = sorted(bws)[int(0.1 * (len(bws) - 1))]
        squeeze = any(x <= q10 for x in recent_bw)
    return {"bar_start_utc": iso_ms(series[-1][0] * 1000), "close": c, "middle": round(m, 2),
            "upper": round(up, 2), "lower": round(lo, 2), "bandwidth_pct": round(bw * 100, 2),
            "bandwidth_rank_120": round(pct, 2) if pct is not None else None, "squeeze_recent": squeeze,
            "position": pos, "events_last_bar": ev}


# Which level of the higher-TF bands price touches first (Coinbase hourly highs/lows 2019-2026).
# Rows: position in the live bands in 0.1 steps from the lower band (0) to the upper band (1);
# values: share of cases where the level above was touched first, median hours to the first touch.
# Below the middle the levels are the lower band and the middle, above it the middle and the upper band.
TOUCH_FIRST = {"4h": [[0.065, 1], [0.228, 4], [0.502, 5], [0.733, 5], [0.91, 1], [0.084, 1], [0.27, 4], [0.514, 6], [0.747, 5], [0.938, 1]], "12h": [[0.075, 3], [0.246, 13], [0.517, 17], [0.698, 12], [0.902, 3], [0.084, 3], [0.278, 12], [0.52, 18], [0.741, 15], [0.941, 3]]}


def live_targets(h1_all, price, p, table):
    """h1_all: hourly (start_ts, close) incl. the open bar; bands = 19 completed p-hour closes + current price"""
    blocks = {}
    for ts, c in h1_all:
        blocks.setdefault(ts - ts % (p * 3600), []).append((ts, c))
    keys = sorted(blocks)
    cur = keys[-1]
    done = [blocks[k][-1][1] for k in keys[:-1] if len(blocks[k]) == p][-19:]
    if len(done) < 19:
        return None
    w = done + [price]
    m = sum(w) / 20
    sd = (sum((x - m) ** 2 for x in w) / 20) ** 0.5
    up, lo = m + 2 * sd, m - 2 * sd
    pos = (price - lo) / (up - lo)
    out = {"middle": round(m, 2), "upper": round(up, 2), "lower": round(lo, 2), "position_0_1": round(pos, 3)}
    if 0 <= pos < 1:
        hi_lvl, lo_lvl = (m, lo) if pos < 0.5 else (up, m)
        names = ("middle", "lower") if pos < 0.5 else ("upper", "middle")
        pu, hrs = table[min(9, int(pos * 10))]
        out.update({"level_above": round(hi_lvl, 2), "level_above_name": names[0],
                    "level_below": round(lo_lvl, 2), "level_below_name": names[1],
                    "p_above_first": pu, "median_hours_to_touch": hrs,
                    "p_by_distance_only": round((price - lo_lvl) / (hi_lvl - lo_lvl), 3)})
    else:
        out["note"] = "outside the bands: no tested first-touch rule"
    return out


# "Orbit" rule (his model, tested 2019-2026): price is inside the live bands of some timeframes; the ruling TF is the
# lowest of 1h/4h/12h/1d/1w whose band still holds the price, and the bet for the next 24 h is toward its middle.
# Out of sample the direction was right 52-54% of the time over 24 h (by UTC hour of the call), nothing over 3-30 days.
ORBIT_HIT_BY_UTC_HOUR = [(0, 9, 0.517), (9, 15, 0.521), (15, 24, 0.536)]

def live_band(done, price):
    w = done[-19:] + [price]
    if len(w) < 20:
        return None
    m = sum(w) / 20
    sd = (sum((x - m) ** 2 for x in w) / 20) ** 0.5
    return m, m + 2 * sd, m - 2 * sd

def orbit_call(h1_all, d1_done, w1_done, price):
    now_s = int(NOW.timestamp())
    done_h = [c for ts, c in h1_all if ts + 3600 <= now_s]
    bands = {"1h": live_band(done_h, price)}
    for p, name in ((4, "4h"), (12, "12h")):
        blocks = {}
        for ts, c in h1_all:
            if ts + 3600 <= now_s:
                blocks.setdefault(ts - ts % (p * 3600), []).append(c)
        cur = now_s - now_s % (p * 3600)
        done = [v[-1] for k, v in sorted(blocks.items()) if len(v) == p and k < cur]
        bands[name] = live_band(done, price)
    bands["1d"] = live_band([c for _, c in d1_done], price)
    bands["1w"] = live_band([c for _, c in w1_done], price)
    ruling = next((k for k in ("1h", "4h", "12h", "1d", "1w") if bands[k] and bands[k][2] <= price <= bands[k][1]), None)
    out = {"price": price, "bands": {k: (None if v is None else {"middle": round(v[0], 2), "upper": round(v[1], 2),
                                                              "lower": round(v[2], 2)}) for k, v in bands.items()}}
    if ruling is None:
        out.update({"ruling_tf": None, "note": "price is outside every band"})
        return out
    m, up, lo = bands[ruling]
    hr = NOW.hour
    hit = next(h for a, b, h in ORBIT_HIT_BY_UTC_HOUR if a <= hr < b)
    out.update({"ruling_tf": ruling, "target_middle": round(m, 2),
                "direction_24h": "up" if m > price else "down",
                "position_in_ruling_band": round((price - lo) / (up - lo), 3) if up > lo else None,
                "oos_hit_24h": hit,
                "note": "direction toward the middle of the lowest band that holds the price; the price target for tomorrow stays near today's price"})
    return out


def bollinger():
    h1_all = candles(3600, pages=2)
    # completed bars only: drop the bar that is still open
    now_s = int(NOW.timestamp())
    h1 = [x for x in h1_all if x[0] + 3600 <= now_s]
    # 4h bars aligned to 00/04/08/... UTC, close = last hourly close of the block
    blocks = {}
    for ts, c in h1:
        blocks.setdefault(ts - ts % 14400, []).append((ts, c))
    h4 = [(k, v[-1][1]) for k, v in sorted(blocks.items()) if len(v) == 4]
    d1 = [x for x in candles(86400) if x[0] + 86400 <= now_s]
    weeks = {}
    for ts, c in d1:
        dt = datetime.fromtimestamp(ts, timezone.utc)
        wk = ts - dt.weekday() * 86400
        weeks.setdefault(wk, []).append((ts, c))
    w1 = [(k, v[-1][1]) for k, v in sorted(weeks.items()) if len(v) == 7]
    res = {"1h": bb_block(h1), "4h": bb_block(h4), "1d": bb_block(d1), "1w": bb_block(w1)}
    above = {k: res[k]["close"] > res[k]["middle"] for k in res}
    ev1, ev4, evd = res["1h"]["events_last_bar"], res["4h"]["events_last_bar"], res["1d"]["events_last_bar"]
    fired = []
    if "mid_down" in ev1: fired.append("1h_mid_down")
    if "lower_break" in ev1: fired.append("1h_lower_break")
    if "lower_reentry" in ev1: fired.append("1h_lower_reentry")
    if "lower_break" in ev1 and res["1h"]["squeeze_recent"]: fired.append("1h_squeeze_break_down")
    if "mid_down" in ev4: fired.append("4h_mid_down")
    if "mid_up" in ev1 and above["4h"] and above["1d"] and above["1w"]: fired.append("all_tf_above_1h_mid_up")
    if "mid_down" in ev1 and not above["4h"] and not above["1d"] and not above["1w"]: fired.append("all_tf_below_1h_mid_down")
    if "mid_up" in ev4 and above["1d"]: fired.append("4h_mid_up_1d_above")
    if "mid_up" in evd: fired.append("1d_mid_up")
    res["setups_fired"] = [{"id": k, "what": BB_SETUPS[k][0], "direction": BB_SETUPS[k][1],
                            "horizon_h": BB_SETUPS[k][2], "oos_hit": BB_SETUPS[k][3], "oos_cases": BB_SETUPS[k][4],
                            "valid_until_utc": iso_ms((h1[-1][0] + 3600 + BB_SETUPS[k][2] * 3600) * 1000)}
                           for k in fired]
    # 4h reversal rule: after a 4h move smaller than 2 sigma, the next 4h more often goes back (54% out of sample)
    r4 = math.log(h1[-1][1] / h1[-5][1])
    res["last_4h_return_pct"] = round(r4 * 100, 3)
    res["last_hour_close_utc"] = iso_ms((h1[-1][0] + 3600) * 1000)
    price = h1_all[-1][1]
    res["orbit"] = orbit_call(h1_all, d1, w1, price)
    res["targets"] = {"price": price, "price_time_utc": iso_ms(now_s * 1000),
                      "4h": live_targets(h1_all, price, 4, TOUCH_FIRST["4h"]),
                      "12h": live_targets(h1_all, price, 12, TOUCH_FIRST["12h"])}
    return res


# ---------- MACD (12, 26, 9) on Heikin-Ashi and on regular candles ----------
# Bars: 1h, 4h (00/04/08... UTC), 12h (00/12 UTC), 1d (00:00 UTC), 1w (Monday 00:00 UTC), built from Coinbase
# BTC-USD candles. Heikin-Ashi: close = (O+H+L+C)/4, open = (previous HA open + previous HA close)/2, seeded with
# (O+C)/2. EMAs start from the first value (as TradingView's ta.ema); 120-900 bars of history make the seed irrelevant.
MACD_SETS = {"standard": (12, 26, 9), "fib": (21, 55, 34)}  # fib: his 21/55/34 set


def candles_ohlc(gran, pages):
    rows = {}
    end = NOW
    for _ in range(pages):
        start = end - timedelta(seconds=gran * 299)
        url = ("https://api.exchange.coinbase.com/products/BTC-USD/candles?granularity=%d&start=%s&end=%s"
               % (gran, start.strftime("%Y-%m-%dT%H:%M:%SZ"), end.strftime("%Y-%m-%dT%H:%M:%SZ")))
        for c in get(url):  # [time, low, high, open, close, volume]
            rows[int(c[0])] = (float(c[3]), float(c[2]), float(c[1]), float(c[4]))
        end = start
    return sorted(rows.items())  # (start_ts, (o, h, l, c)), the last bar may still be open


def resample(bars, key):
    """bars: (start_ts, (o, h, l, c)); key(ts) -> start of the bigger bar"""
    out = {}
    for ts, (o, h, l, c) in bars:
        k = key(ts)
        if k not in out:
            out[k] = [o, h, l, c]
        else:
            b = out[k]; b[1] = max(b[1], h); b[2] = min(b[2], l); b[3] = c
    res = [(k, tuple(v)) for k, v in sorted(out.items())]
    # the oldest bigger bar is partial when the history starts inside it
    return res[1:] if bars and key(bars[0][0]) != bars[0][0] else res


def heikin_ashi(bars):
    out = []
    for i, (ts, (o, h, l, c)) in enumerate(bars):
        hc = (o + h + l + c) / 4
        ho = (o + c) / 2 if i == 0 else (out[-1][1][0] + out[-1][1][3]) / 2
        out.append((ts, (ho, max(h, ho, hc), min(l, ho, hc), hc)))
    return out


def ema(xs, n):
    a, out = 2 / (n + 1), []
    for x in xs:
        out.append(x if not out else a * x + (1 - a) * out[-1])
    return out


def macd_series(closes, params):
    fast, slow, sg = params
    line = [f_ - s_ for f_, s_ in zip(ema(closes, fast), ema(closes, slow))]
    sig = ema(line, sg)
    return line, sig, [l_ - s_ for l_, s_ in zip(line, sig)]


def macd_point(line, sig, hist, i):
    m, s, h, pm, ps, ph = line[i], sig[i], hist[i], line[i - 1], sig[i - 1], hist[i - 1]
    cross = "bullish" if pm <= ps and m > s else "bearish" if pm >= ps and m < s else None
    zero = "up" if pm <= 0 < m else "down" if pm >= 0 > m else None
    j = i
    while j > 0 and (hist[j] > 0) == (hist[j - 1] > 0):
        j -= 1
    return {"macd": round(m, 2), "signal": round(s, 2), "hist": round(h, 2), "hist_prev": round(ph, 2),
            "line_vs_zero": "above" if m > 0 else "below",
            "hist_side": "positive" if h > 0 else "negative",
            "hist_change": "rising" if h > ph else "falling",
            "hist_size": "expanding" if abs(h) > abs(ph) else "shrinking",
            "cross_last_bar": cross, "zero_cross_last_bar": zero, "bars_since_signal_cross": i - j}


def macd_tf(bars, sec, ha, params):
    """bars incl. the open one; 'bar' = last completed bar, 'live' = the open bar as a chart shows it now"""
    now_s = int(NOW.timestamp())
    src = heikin_ashi(bars) if ha else bars
    line, sig, hist = macd_series([b[1][3] for b in src], params)
    done = [i for i, (ts, _) in enumerate(src) if ts + sec <= now_s]
    i = done[-1]
    o, h, l, c = src[i][1]
    out = {"bars_used": i + 1, "bar_start_utc": iso_ms(src[i][0] * 1000),
           "bar_open": round(o, 2), "bar_close": round(c, 2),
           "bar_color": "green" if c >= o else "red", **macd_point(line, sig, hist, i)}
    if i + 1 < len(src):
        lo_, lc_ = src[-1][1][0], src[-1][1][3]
        lv = macd_point(line, sig, hist, len(src) - 1)
        out["live"] = {"bar_start_utc": iso_ms(src[-1][0] * 1000), "bar_open": round(lo_, 2),
                       "bar_close": round(lc_, 2), "bar_color": "green" if lc_ >= lo_ else "red",
                       **{k: lv[k] for k in ("macd", "signal", "hist", "line_vs_zero", "hist_side",
                                              "hist_change", "hist_size", "cross_last_bar")}}
    return out


def macd_all():
    h1 = candles_ohlc(3600, 3)
    h6 = candles_ohlc(21600, 2)
    d1 = candles_ohlc(86400, 6)  # ~1800 days: enough weeks for the 55-period EMA
    week = lambda ts: ts - datetime.fromtimestamp(ts, timezone.utc).weekday() * 86400
    tfs = {"1h": (h1, 3600), "4h": (resample(h1, lambda t: t - t % 14400), 14400),
           "12h": (resample(h6, lambda t: t - t % 43200), 43200), "1d": (d1, 86400),
           "1w": (resample(d1, week), 604800)}
    res = {}
    for ha, name, pset in ((True, "heikin_ashi", "standard"), (False, "regular", "standard"),
                           (True, "heikin_ashi_fib", "fib")):
        params = MACD_SETS[pset]
        res[name] = {"params": list(params), "source": "Coinbase BTC-USD",
                     **{tf: macd_tf(b, sec, ha, params) for tf, (b, sec) in tfs.items()}}
    return res


# ---------- main ----------
# Halving-cycle phase call (tested 2017-2026 walk-forward by year, see README).
# Mean log return over the next h days, by 60-day bin of days since the last halving, learned from 2011-2026.
HALVINGS = ["2012-11-28", "2016-07-09", "2020-05-11", "2024-04-20"]
HALVING_TABLE = {"1": {"0": 0.00164, "1": 0.00718, "2": 0.00513, "3": 0.00528, "4": 0.00311, "5": 0.00989, "6": 0.00116, "7": 0.00228, "8": 0.00342, "9": -0.0024, "10": -0.00409, "11": -0.00226, "12": -0.00549, "13": 0.00092, "14": -0.00141, "15": -0.00272, "16": 0.00261, "17": 0.00749, "18": 0.00156, "19": -0.00271, "20": 0.00122, "21": 0.00527, "22": -0.00104, "23": 0.0049}, "3": {"0": 0.00486, "1": 0.02137, "2": 0.01451, "3": 0.01612, "4": 0.0101, "5": 0.02917, "6": 0.00309, "7": 0.00761, "8": 0.00967, "9": -0.00726, "10": -0.01287, "11": -0.0062, "12": -0.01605, "13": 0.00232, "14": -0.00447, "15": -0.0075, "16": 0.00754, "17": 0.02354, "18": 0.00289, "19": -0.00835, "20": 0.00529, "21": 0.01482, "22": -0.00389, "23": 0.01774}, "7": {"0": 0.00983, "1": 0.05451, "2": 0.02857, "3": 0.03647, "4": 0.02888, "5": 0.06633, "6": 0.00419, "7": 0.01596, "8": 0.02847, "9": -0.02308, "10": -0.02669, "11": -0.01444, "12": -0.03481, "13": 0.00204, "14": -0.00989, "15": -0.01725, "16": 0.0182, "17": 0.05392, "18": 0.0038, "19": -0.01101, "20": 0.00753, "21": 0.0348, "22": -0.00625, "23": 0.04055}, "30": {"0": 0.07276, "1": 0.22337, "2": 0.10733, "3": 0.13235, "4": 0.16305, "5": 0.23015, "6": 0.03203, "7": 0.06807, "8": 0.12499, "9": -0.12786, "10": -0.08951, "11": -0.04997, "12": -0.13765, "13": -0.00113, "14": -0.0591, "15": -0.01158, "16": 0.10015, "17": 0.18174, "18": 0.01249, "19": -0.03672, "20": 0.05824, "21": 0.07727, "22": 0.11488, "23": 0.04069}, "90": {"0": 0.47566, "1": 0.48871, "2": 0.3626, "3": 0.45146, "4": 0.59674, "5": 0.40174, "6": 0.15182, "7": 0.31376, "8": -0.0765, "9": -0.30133, "10": -0.21758, "11": -0.27635, "12": -0.18124, "13": -0.13458, "14": -0.08567, "15": 0.23183, "16": 0.45909, "17": 0.27702, "18": -0.06533, "19": 0.00515, "20": 0.31123, "21": 0.0824, "22": 0.32425, "23": 0.0608}}
HALVING_BETA = {"1": 0.193, "3": 0.195, "7": 0.17, "30": 0.149, "90": 0.301}
HALVING_STATS = {  # out-of-sample direction hit rate 2017-2026, share of up moves, independent cases, hit 2022-2026
    "1": [0.510, 0.517, 3550, 0.511], "3": [0.534, 0.536, 1182, 0.550], "7": [0.525, 0.527, 506, 0.544],
    "30": [0.584, 0.546, 117, 0.603], "90": [0.689, 0.564, 38, 0.724]}
HORIZON_NAMES = {"1": "1d", "3": "3d", "7": "7d", "30": "1m", "90": "3m"}

def cycle_call(price):
    now = datetime.now(timezone.utc)
    last = max(h for h in HALVINGS if h <= now.strftime("%Y-%m-%d"))
    days = (now - datetime.strptime(last, "%Y-%m-%d").replace(tzinfo=timezone.utc)).days
    b = str(min(days // 60, 26))
    out = {"model": "halving_phase", "days_since_halving": days, "bin": int(b), "price": price, "horizons": {}}
    for h, tab in HALVING_TABLE.items():
        mu = tab.get(b)
        if mu is None:
            continue
        hit, up, n, hit_recent = HALVING_STATS[h]
        out["horizons"][HORIZON_NAMES[h]] = {
            "direction": "up" if mu > 0 else "down",
            "target": round(price * math.exp(mu * HALVING_BETA[h])),
            "past_cycles_mean_pct": round((math.exp(mu) - 1) * 100, 1),
            "oos_hit": hit, "base_up_rate": up, "independent_cases": n, "oos_hit_2022_2026": hit_recent}
    return out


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
    snap["bollinger"] = run("bollinger", bollinger)
    mc = run("macd", macd_all)
    snap["macd_ha"] = mc and mc["heikin_ashi"]
    snap["macd_regular"] = mc and mc["regular"]
    snap["macd_ha_fib"] = mc and mc["heikin_ashi_fib"]
    bb, op = snap["bollinger"], snap["options"]
    if bb and op and op.get("dvol"):
        sig4 = op["dvol"] / 100 * math.sqrt(4 / 8760) * 100
        z = bb["last_4h_return_pct"] / sig4
        snap["reversal_4h"] = {"last_4h_return_pct": bb["last_4h_return_pct"], "sigma_4h_pct": round(sig4, 3),
                               "z": round(z, 2),
                               "direction": (None if abs(z) >= 2 or bb["last_4h_return_pct"] == 0 else
                                             ("down" if bb["last_4h_return_pct"] > 0 else "up")),
                               "oos_hit": 0.54 if abs(z) < 2 else None,
                               "note": "next 4h more often moves back after a move under 2 sigma; size is small (0.01-0.04%)"}

    cb, kr, us = snap["coinbase"], snap["kraken"], snap["usdt_spot"]
    if cb or kr:
        snap["cycle_call"] = run("cycle_call", lambda: cycle_call((cb or kr)["price"]))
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
    if snap.get("cycle_call") and "cycle_call" not in row:
        row["cycle_call"] = {"at": snap["generated_at"], **snap["cycle_call"]}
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
