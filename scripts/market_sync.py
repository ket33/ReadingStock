"""End-of-day market sync. No AI credentials. Run with --apply to write.

Only completed sessions are eligible. Read from the DB checkpoint, fetch
dated, per-symbol daily bars, and insert absent keys only. Reruns are safe.
"""
import argparse
import concurrent.futures as futures
import csv
import datetime as dt
import io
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


def request(url, *, timeout=45, attempts=4, **kw):
    for attempt in range(attempts):
        try:
            r = session().request("POST" if "json" in kw else "GET", url,
                                  timeout=timeout, allow_redirects=False, **kw)
            if 200 <= r.status_code < 300:
                return r
            if r.status_code not in (429, 500, 502, 503, 504, 520, 522, 524):
                break
            time.sleep(10 if r.status_code == 429 else 2 ** attempt)
        except requests.RequestException:
            if attempt == attempts - 1:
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


def yahoo_chart(symbol, period="6mo"):
    res = request("https://query1.finance.yahoo.com/v8/finance/chart/" + symbol,
                  params={"range": period, "interval": "1d"},
                  headers={"User-Agent": "Mozilla/5.0"}).json()["chart"]["result"][0]
    require(res["meta"]["symbol"] == symbol, f"{symbol}: wrong symbol")
    return res


def yahoo_closes(code):
    zone = KR if code in ("KS11", "KQ11") else NY
    res = yahoo_chart(SYMBOLS[code])
    return {dt.datetime.fromtimestamp(t, zone).date().isoformat(): round(float(v), 2)
            for t, v in zip(res["timestamp"], res["indicators"]["quote"][0]["close"])
            if v and math.isfinite(v) and v > 0}


def fdr_closes(code, now):
    import FinanceDataReader as fdr
    df = fdr.DataReader(code, now.date() - dt.timedelta(days=175))
    return {d.date().isoformat(): round(float(v), 2)
            for d, v in df.Close.dropna().items() if math.isfinite(v) and v > 0}


def naver_closes(code, last):
    label = {"KS11": "KOSPI", "KQ11": "KOSDAQ"}[code]
    data = request(f"https://m.stock.naver.com/api/index/{label}/price",
                   params={"pageSize": 60, "page": 1},
                   headers={"User-Agent": "Mozilla/5.0", "Referer": "https://m.stock.naver.com/"}).json()
    return {x["localTradedAt"]: float(x["closePrice"].replace(",", ""))
            for x in data if x["localTradedAt"] <= last}


def index_closes(code, now):
    korean = code in ("KS11", "KQ11")
    last = cutoff(now, KR if korean else NY)
    final = naver_closes(code, last) if korean else {}
    if korean:
        require(bool(final), f"{code}: no confirmation data")
    for alternate in (False, True):
        try:
            raw = fdr_closes(code, now) if alternate else yahoo_closes(code)
            values = {d: v for d, v in raw.items() if d <= last}
            require(len(values) >= 55 and
                    (now.date() - dt.date.fromisoformat(max(values))).days <= 8,
                    f"{code}: upstream stale or short")
            if korean:
                # A successful Yahoo response may still be a session behind.
                # The KRX cache must pass the very same dated Naver check.
                require(max(final) == max(values), f"{code}: date not confirmed")
                require(all(d in values and abs(values[d] - v) <= .011
                            for d, v in final.items() if d >= START),
                        f"{code}: unconfirmed close")
            return values
        except Exception as exc:
            if alternate:
                raise
            print(f"::warning::{code}: primary feed unavailable or unconfirmed "
                  f"({type(exc).__name__}), checking alternate feed")


def indices(now):
    # Read-only legacy callers request a complete set.
    return {c: index_closes(c, now) for c in SYMBOLS}


def sync_index(code, now, apply, check):
    values = index_closes(code, now)
    saved = select("market_indices", "date", select="date,close", index_code="eq." + code,
                   date="gte." + START)
    have = {r["date"] for r in saved if r["close"] and r["close"] > 0}
    require(have and max(have) >= min(values), f"{code}: need longer history")
    rows = [dict(index_code=code, date=d, close=v) for d, v in values.items()
            if d >= START and d not in have]
    print(code, "stored", max(have), "due", max(values), "missing", len(rows))
    if check:
        require(not rows, f"{code}: missing closes")
        latest = max(values)
        require(any(r["date"] == latest and r["close"] == values[latest] for r in saved),
                f"{code}: latest index close mismatch")
    if apply and rows:
        insert("market_indices", rows)
        got = select("market_indices", "date", select="date,close", index_code="eq." + code,
                     date="gte." + min(r["date"] for r in rows))
        actual = {r["date"]: r["close"] for r in got}
        require(all(actual.get(r["date"]) == r["close"] for r in rows),
                f"{code}: index verification failed")
    return set(values)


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


REFERENCES = ("005930", "000660", "035420")


def reference_volumes(code, start, last):
    # Naver's displayed price may include another venue. Only use the dated
    # volume to establish the session and reject an intraday listing.
    rows = request(f"https://m.stock.naver.com/api/stock/{code}/price",
                   params={"pageSize": 60, "page": 1},
                   headers={"User-Agent": "Mozilla/5.0", "Referer": "https://m.stock.naver.com/"},
                   timeout=12, attempts=2).json()
    return {r["localTradedAt"]: int(r["accumulatedTradingVolume"])
            for r in rows if start <= r["localTradedAt"] <= last
            and int(r["accumulatedTradingVolume"]) > 0}


def listing_calendar(now, checkpoint):
    last = cutoff(now, KR)
    start = max(START, (dt.date.fromisoformat(checkpoint) - dt.timedelta(days=7)).isoformat())
    volumes = {}
    with futures.ThreadPoolExecutor(3) as pool:
        jobs = {pool.submit(reference_volumes, c, start, last): c for c in REFERENCES}
        for job in futures.as_completed(jobs):
            try:
                data = job.result()
                if checkpoint in data:
                    volumes[jobs[job]] = data
            except Exception as exc:
                print(f"::warning::Volume reference unavailable ({type(exc).__name__})")
    votes = Counter(day for data in volumes.values() for day in data)
    days = {day for day, count in votes.items() if count >= 2}
    require(checkpoint in days and max(days) == max(votes), "stock session not confirmed")
    require((now.date() - dt.date.fromisoformat(max(days))).days <= 8, "stock calendar stale")
    return days, volumes


def matches_krx_bar(code, day, price, volume):
    chart = yahoo_chart(code + ".KS", "3mo")
    meta = chart["meta"]
    require(meta["currency"] == "KRW" and meta["exchangeName"] == "KSC",
            "unexpected reference market")
    last = dt.datetime.fromtimestamp(meta["regularMarketTime"], KR)
    target = dt.date.fromisoformat(day)
    if last.date() < target or (last.date() == target and last.time() < dt.time(15, 30)):
        return False
    quote = chart["indicators"]["quote"][0]
    for stamp, close, qty in zip(chart["timestamp"], quote["close"], quote["volume"]):
        if dt.datetime.fromtimestamp(stamp, KR).date() == target:
            return (close, qty) == (price, volume)
    return False


def confirm_listing(day, references, volumes):
    # The latest Naver bar can aggregate multiple venues until the next session.
    # Require a quorum from one feed, never combine two single-source votes.
    matches = sum(volumes.get(code, {}).get(day) == volume
                  for code, (_, volume) in references.items())
    if matches >= 2:
        return "Naver volume", matches
    confirmed = 0
    for code, (price, volume) in references.items():
        try:
            if matches_krx_bar(code, day, price, volume):
                confirmed += 1
        except (RuntimeError, KeyError, TypeError, IndexError, ValueError) as exc:
            print(f"::warning::{day}: {code} reference unavailable ({type(exc).__name__})")
        if confirmed >= 2:
            return "Yahoo KRX close and volume", confirmed
    raise RuntimeError(f"{day}: unconfirmed or intraday KRX snapshot "
                       f"(Naver {matches}, Yahoo {confirmed})")


def listing_prices(codes, day, volumes):
    # One date-specific file replaces thousands of individual requests from
    # the hosted runner. It may exist before market close, so verify identity,
    # market coverage, final trading volumes and monetary units before writes.
    require(dt.date.fromisoformat(day).isoformat() == day, "invalid listing date")
    url = ("https://raw.githubusercontent.com/FinanceData/fdr_krx_data_cache/"
           f"refs/heads/master/data/listing/krx/{day}.csv")
    data = request(url, timeout=20, attempts=2).content.decode("utf-8-sig")
    wanted = set(codes)
    references = {}
    records = {}
    seen = set()
    for r in csv.DictReader(io.StringIO(data)):
        code = r["Code"]
        require(code and code not in seen, f"{day}: duplicate or empty listing code")
        seen.add(code)
        if code not in wanted and code not in REFERENCES:
            continue
        volume = int(r["Volume"])
        require(volume >= 0, f"{day}: invalid volume")
        if volume == 0:
            continue
        price, shares, cap = int(r["Close"]), int(r["Stocks"]), int(r["Marcap"])
        require(0 < int(r["Low"]) <= price <= int(r["High"]) < 10**8
                and 0 < shares < 10**12 and cap == price * shares,
                f"{day}: invalid price or market cap {code}")
        if code in REFERENCES:
            references[code] = (price, volume)
        if code in wanted:
            records[code, day] = dict(stock_code=code, date=day, close=price, market_cap=cap)
    require(len(records) >= .90 * len(wanted), f"{day}: insufficient KRX coverage")
    source, matches = confirm_listing(day, references, volumes)
    print("Validated KRX listing", day, source, "matches", matches, "eligible", len(records))
    return records


def stock_sessions(now, checkpoint):
    # Use a quorum of dated, actively traded stocks. No index feed is
    # required to collect stocks, even if all four index feeds are offline.
    last = cutoff(now, KR)
    start = max(START, (dt.date.fromisoformat(checkpoint) - dt.timedelta(days=7)).isoformat())
    size = max(12, (dt.date.fromisoformat(last) - dt.date.fromisoformat(start)).days + 5)
    votes = Counter()
    for code in REFERENCES:
        try:
            sessions = {r["date"][:10] for r in history(code, size)
                        if start <= r["date"][:10] <= last and bar(code, r)}
            if checkpoint in sessions:
                votes.update(sessions)
        except Exception as exc:
            print(f"::warning::Calendar reference {code} unavailable ({type(exc).__name__})")
    days = {d for d, n in votes.items() if n >= 2}
    require(checkpoint in days and max(days) == max(votes), "stock session not confirmed")
    require((now.date() - dt.date.fromisoformat(max(days))).days <= 8, "stock calendar stale")
    require(len(days) <= 90, "use a longer historical backfill")
    return days


def check_latest(codes, due, volumes, scr, repair):
    """Verify the entire latest listing, even if the coverage threshold was met."""
    expected = listing_prices(codes, due, volumes)

    def snapshot():
        actual = select("prices", "stock_code", select="stock_code,date,close,market_cap",
                        date="eq." + due)
        return {(r["stock_code"], r["date"]): r for r in actual}

    saved = snapshot()
    missing = [v for k, v in expected.items() if k not in saved]
    if repair and missing:
        insert("prices", missing)
        saved = snapshot()
    conflicts = sum(saved.get(k) != v for k, v in expected.items())

    def stale_count(rows):
        return sum(1 for r in rows if (v := expected.get((r["stock_code"], due))) and
                   (r["price_date"] != due or r["price"] != v["close"]
                    or r["market_cap"] != v["market_cap"]))

    stale = stale_count(scr)
    if repair and not conflicts and (stale or missing):
        db("rpc/refresh_screener", rows={})
        scr = select("screener", "stock_code", select="stock_code,price_date,price,market_cap")
        require(len(scr) > .90 * len(codes), "incomplete screener readback")
    require(not conflicts, f"{due}: KRX listing differs from saved prices ({conflicts})")
    require(not stale_count(scr), f"{due}: stale screener values")
    if repair and (missing or stale):
        print("MARKET_REPAIRED", due, "prices", len(missing), "screener", stale)


def sync_prices(now, apply, check):
    codes = sorted(x["stock_code"] for x in select("companies", "stock_code", select="stock_code"))
    scr = select("screener", "stock_code", select="stock_code,price_date,price,market_cap")
    require(len(codes) > 1000 and len(scr) > 0.90 * len(codes), "unusual company count")
    dates = Counter(x["price_date"] for x in scr if x["price_date"] and x["price"] and x["market_cap"])
    checkpoint = max(d for d, n in dates.items() if n >= len(codes) * .85)
    hosted = os.getenv("GITHUB_ACTIONS") == "true"
    if hosted:
        days, volumes = listing_calendar(now, checkpoint)
    else:
        days = stock_sessions(now, checkpoint)
    due = max(days)
    print("screener", checkpoint, "due", due, "coverage", dates[due])
    if check:
        require(dates[due] >= .90 * len(codes), "stale prices")
        if hosted:
            check_latest(codes, due, volumes, scr, repair=False)
        return days
    if checkpoint == due and dates[due] >= .95 * len(codes) and os.getenv("AUDIT_RECENT") != "1":
        if hosted and apply:
            check_latest(codes, due, volumes, scr, repair=True)
        return days
    if hosted:
        # An unavailable past file must never hold up a newer session.
        records, failed = {}, []
        for day in sorted(days, reverse=True):
            try:
                records.update(listing_prices(codes, day, volumes))
            except Exception as exc:
                failed.append(day)
                print(f"::warning::{day}: KRX snapshot rejected ({type(exc).__name__})")
        require(records, "no validated KRX snapshots")
    else:
        records, failed = collect(codes, days)
    old = load_prices(codes, min(days))
    new = [r for key, r in sorted(records.items()) if key not in old]
    print("missing daily bars", len(new), "range", min(days), max(days))
    if not apply:
        return days
    insert("prices", new)
    actual = load_prices(codes, min(days))
    for x in new:
        require(actual.get((x["stock_code"], x["date"])) == x, "price verification failed")
    db("rpc/refresh_screener", rows={})
    print("refreshed screener")
    after = select("screener", "stock_code", select="stock_code,price_date,price,market_cap")
    require(sum(row["price_date"] == due for row in after) >= .90 * len(codes),
            "screener delayed")
    for row in after:
        key = (row["stock_code"], due)
        if key in actual:
            require(row["price_date"] == due and row["price"] == actual[key]["close"]
                    and row["market_cap"] == actual[key]["market_cap"], "screener mismatch")
    if hosted:
        require(not failed, f"missing KRX snapshots {failed}")
    else:
        require(not [c for c in failed if any((c, d) in old for d in days)],
                "missing recently active symbols. Retry with AUDIT_RECENT=1")
    return days


def run(apply=False, check=False):
    now = dt.datetime.now(dt.timezone.utc)
    errors = []
    calendars = {}

    def attempt(label, fn, *args):
        try:
            return fn(*args), None
        except Exception as exc:
            # Avoid URLs, request headers and raw payloads in CI logs.
            reason = str(exc) if type(exc) is RuntimeError else type(exc).__name__
            return None, f"{label}: {reason}"

    def record(label, outcome):
        sessions, error = outcome
        if error:
            errors.append(error)
            print("::warning::" + error)
        else:
            calendars[label] = sessions

    # Complete price writes and the screener refresh before touching any index.
    record("prices", attempt("prices", sync_prices, now, apply, check))
    with futures.ThreadPoolExecutor(max_workers=len(SYMBOLS)) as pool:
        jobs = {pool.submit(attempt, code, sync_index, code, now, apply, check): code
                for code in SYMBOLS}
        for job in futures.as_completed(jobs):
            record(jobs[job], job.result())

    # Report lag after successful writes. A late feed must not veto its peers.
    if "prices" in calendars:
        for code in ("KS11", "KQ11"):
            if code in calendars:
                missing = sorted(calendars["prices"] - calendars[code])
                if missing:
                    errors.append(f"{code}: missing Korean sessions {missing[:5]}")
        if all(code in calendars for code in ("KS11", "KQ11")):
            shared = calendars["KS11"] & calendars["KQ11"]
            if shared and max(shared) > max(calendars["prices"]):
                errors.append(f"prices: calendar behind confirmed session {max(shared)}")
    since = max(START, (now.date() - dt.timedelta(days=100)).isoformat())
    for a, b in (("KS11", "KQ11"), ("US500", "IXIC")):
        if a in calendars and b in calendars:
            for code, peer in ((a, b), (b, a)):
                missing = sorted(d for d in calendars[peer] - calendars[code] if d >= since)
                if missing:
                    errors.append(f"{code}: session mismatch {missing[:5]}")
    if errors:
        raise RuntimeError("Incomplete market sync: " + "; ".join(errors))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true")
    mode.add_argument("--check", action="store_true")
    args = parser.parse_args()
    run(args.apply, args.check)
