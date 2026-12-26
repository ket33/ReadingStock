"""End-of-day market sync. No AI credentials. Run with --apply to write.

Only completed sessions are eligible. Read from the DB checkpoint, fetch
dated, per-symbol daily bars, and insert absent keys only. Reruns are safe.
"""
import argparse
import concurrent.futures as futures
import datetime as dt
import math
import os
import threading
import time
from collections import Counter
from zoneinfo import ZoneInfo

import requests

KR = ZoneInfo("Asia/Seoul")
NY = ZoneInfo("America/New_York")
SYMBOLS = {"KS11": "^KS11", "KQ11": "^KQ11", "US500": "^GSPC", "IXIC": "^IXIC"}
LOCAL = threading.local()
START = "2026-12-24"  # Last reconciled session at deployment


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def session():
    if not hasattr(LOCAL, "s"):
        LOCAL.s = requests.Session()
    return LOCAL.s


def request(url, **kw):
    for attempt in range(4):
        try:
            r = session().request("POST" if "json" in kw else "GET", url,
                                  timeout=45, allow_redirects=False, **kw)
            if 200 <= r.status_code < 300:
                return r
            if r.status_code not in (429, 500, 502, 503, 504, 520, 522, 524):
                break
            time.sleep(10 if r.status_code == 429 else 2 ** attempt)
        except requests.RequestException:
            if attempt == 3:
                raise RuntimeError("network unavailable") from None
            time.sleep(2 ** attempt)
    raise RuntimeError(f"HTTP {r.status_code}")


def db(table, params=None, rows=None):
    url = os.environ["SUPABASE_URL"].rstrip("/").removesuffix("/rest/v1").removesuffix("/rest")
    key = os.environ["SUPABASE_SERVICE_KEY"]
    h = {"apikey": key, "Authorization": "Bearer " + key}
    kw = {}
    if rows is not None:
        kw["json"] = rows
        if not table.startswith("rpc/"):
            h["Prefer"] = "resolution=ignore-duplicates,return=minimal"
    r = request(url + "/rest/v1/" + table, params=params, headers=h, **kw)
    return r.json() if r.content else None


def select(table, order, **params):
    out = []
    while True:
        page = db(table, dict(params, order=order, limit=1000, offset=len(out)))
        out.extend(page)
        if len(page) < 1000:
            return out


def insert(table, rows):
    key = "stock_code" if table == "prices" else "index_code"
    for i in range(0, len(rows), 500):
        db(table, {"on_conflict": key + ",date"}, rows[i:i + 500])


def cutoff(now, zone):
    local = now.astimezone(zone)
    # Allow closing auctions and vendor delays. Never ingest today's live bar.
    return (local.date() - dt.timedelta(days=int(local.hour < 17))).isoformat()


def indices(now):
    result = {}
    for code, symbol in SYMBOLS.items():
        zone = KR if code in ("KS11", "KQ11") else NY
        last = cutoff(now, zone)
        try:
            res = request("https://query1.finance.yahoo.com/v8/finance/chart/" + symbol,
                          params={"range": "6mo", "interval": "1d"},
                          headers={"User-Agent": "Mozilla/5.0"}).json()["chart"]["result"][0]
            times = res["timestamp"]
            closes = res["indicators"]["quote"][0]["close"]
            values = {dt.datetime.fromtimestamp(t, zone).date().isoformat(): round(float(v), 2)
                      for t, v in zip(times, closes) if v and math.isfinite(v) and v > 0}
        except (RuntimeError, ValueError, TypeError, KeyError, IndexError):
            import FinanceDataReader as fdr
            df = fdr.DataReader(code, now.date() - dt.timedelta(days=175))
            values = {d.date().isoformat(): round(float(v), 2)
                      for d, v in df.Close.dropna().items() if v > 0}
        if zone == KR:
            # A cached listing can contain an intraday snapshot even after closing.
            label = "KOSPI" if code == "KS11" else "KOSDAQ"
            data = request(f"https://m.stock.naver.com/api/index/{label}/price",
                           params={"pageSize": 60, "page": 1},
                           headers={"User-Agent": "Mozilla/5.0", "Referer": "https://m.stock.naver.com/"}).json()
            final = {x["localTradedAt"]: float(x["closePrice"].replace(",", ""))
                     for x in data if x["localTradedAt"] <= last}
            require(final and max(final) == max(d for d in values if d <= last),
                    f"{code}: date not confirmed")
            require(all(d in values and abs(values[d] - v) <= .011 for d, v in final.items()
                        if d >= START), f"{code}: unconfirmed close")
        result[code] = {d: v for d, v in values.items() if d <= last}
        require(len(result[code]) >= 55 and (now.date() - dt.date.fromisoformat(max(result[code]))).days <= 8,
                f"{code} upstream stale or short")
    for a, b in (("KS11", "KQ11"), ("US500", "IXIC")):
        since = (now.date() - dt.timedelta(days=100)).isoformat()
        require({d for d in result[a] if d >= since} == {d for d in result[b] if d >= since},
                f"{a}/{b} session mismatch")
    return result


def history(code, size):
    url = "https://finance.daum.net/api/quote/A" + code + "/days"
    rows = request(url, params={"perPage": size}, headers={
        "Referer": "https://finance.daum.net/", "User-Agent": "Mozilla/5.0"
    }).json()["data"]
    require(all(r["symbolCode"] == "A" + code for r in rows), "ticker mismatch")
    return rows


def bar(code, r):
    if not r.get("accTradeVolume") or r["accTradeVolume"] <= 0:
        return None
    price, shares = r["tradePrice"], r["listedSharesCount"]
    require(0 < price < 1e8 and 0 < shares < 1e12 and int(shares) == shares,
            f"invalid daily record {code}")
    return {"stock_code": code, "date": r["date"][:10], "close": price,
            "market_cap": round(price * shares)}


def load_prices(codes, start):
    result = {}
    for i in range(0, len(codes), 60):
        sub = ",".join(codes[i:i + 60])
        rows = select("prices", "stock_code,date", select="stock_code,date,close,market_cap",
                      stock_code="in.(" + sub + ")", date="gte." + start)
        result.update({(r["stock_code"], r["date"]): r for r in rows})
    return result


def collect(codes, days):
    records = {}
    failures = []
    def by_code(code):
        time.sleep(0.35)
        return [bar(code, x) for x in history(code, max(8, len(days) + 5))
                if x["date"][:10] in days]
    with futures.ThreadPoolExecutor(5) as pool:
        tasks = {pool.submit(by_code, c): c for c in codes}
        for task in futures.as_completed(tasks):
            code = tasks[task]
            try:
                for row in task.result():
                    if row:
                        records[(code, row["date"])] = row
            except Exception:
                failures.append(code)
    if failures:
        print("::warning::Quote retrieval errors", len(failures), sorted(failures)[:30])
    counts = Counter(d for c, d in records)
    for d in sorted(days):
        require(counts[d] >= 0.90 * len(codes), f"{d} only {counts[d]} eligible prices")
    return records, failures


def run(apply=False, check=False):
    now = dt.datetime.now(dt.timezone.utc)
    idx = indices(now)
    index_rows = []
    for code, values in idx.items():
        saved = select("market_indices", "date", select="date,close", index_code="eq." + code,
                       date="gte." + START)
        have = {r["date"] for r in saved if r["close"] and r["close"] > 0}
        require(have and max(have) >= min(values), f"{code}: need longer history")
        index_rows.extend(dict(index_code=code, date=d, close=v) for d, v in values.items()
                          if d >= START and d not in have)
        print(code, "stored", max(have), "due", max(values))
    codes = sorted(x["stock_code"] for x in select("companies", "stock_code", select="stock_code"))
    scr = select("screener", "stock_code", select="stock_code,price_date,price,market_cap")
    require(len(codes) > 1000 and len(scr) > 0.90 * len(codes), "unusual company count")
    dates = Counter(x["price_date"] for x in scr if x["price_date"] and x["price"] and x["market_cap"])
    due = max(idx["KS11"])
    checkpoint = max(d for d, n in dates.items() if n >= len(codes) * .85)
    print("screener", checkpoint, "due", due, dates[due], "missing index rows", len(index_rows))
    require(checkpoint >= min(idx["KS11"]), "gap exceeds source window")
    # A second price feed detects a frozen calendar.
    reference = history("005930", 12)
    latest = max(x["date"][:10] for x in reference if x["date"][:10] <= cutoff(now, KR))
    require(latest == due, f"market calendar discrepancy {latest} vs {due}")
    if check:
        require(not index_rows and dates[due] >= .90 * len(codes), "stale data")
        return
    if index_rows and apply:
        insert("market_indices", index_rows)
        for code in set(x["index_code"] for x in index_rows):
            got = select("market_indices", "date", select="date,close", index_code="eq." + code,
                         date="gte." + min(x["date"] for x in index_rows if x["index_code"] == code))
            actual = {x["date"]: x["close"] for x in got}
            require(all(actual.get(r["date"]) == r["close"] for r in index_rows
                        if r["index_code"] == code), "index verification failed")
    if checkpoint == due and dates[due] >= .95 * len(codes) and os.getenv("AUDIT_RECENT") != "1":
        return
    # Include a trailing overlap for late reports. Never replace verified historical rows.
    days = {d for d in idx["KS11"] if d >= max(START, (
        dt.date.fromisoformat(checkpoint) - dt.timedelta(days=7)).isoformat())}
    require(len(days) <= 90, "use a longer historical backfill")
    old = load_prices(codes, min(days))
    records, failed = collect(codes, days)
    new = [r for key, r in sorted(records.items()) if key not in old]
    print("missing daily bars", len(new), "range", min(days), max(days))
    if not apply:
        return
    insert("prices", new)
    actual = load_prices(codes, min(days))
    for x in new:
        require(actual.get((x["stock_code"], x["date"])) == x, "price verification failed")
    print("refreshed", db("rpc/refresh_screener", rows={}))
    after = select("screener", "stock_code", select="stock_code,price_date,price,market_cap")
    require(sum(row["price_date"] == due for row in after) >= .90 * len(codes),
            "screener delayed")
    for row in after:
        key = (row["stock_code"], due)
        if key in actual:
            require(row["price_date"] == due and row["price"] == actual[key]["close"]
                    and row["market_cap"] == actual[key]["market_cap"], "screener mismatch")
    require(not [c for c in failed if any((c, d) in old for d in days)],
            "missing recently active symbols. Retry with AUDIT_RECENT=1")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true")
    mode.add_argument("--check", action="store_true")
    args = parser.parse_args()
    run(args.apply, args.check)
