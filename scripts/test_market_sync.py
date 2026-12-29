from datetime import date, datetime, timedelta, timezone
from unittest import TestCase, main
from unittest.mock import patch
import market_sync as m


class Markets(TestCase):
    def test_exchange_dates(self):
        now = datetime(2026, 12, 24, 8, 30, tzinfo=timezone.utc)
        self.assertEqual(m.cutoff(now, m.KR), "2026-12-24")
        self.assertEqual(m.cutoff(now, m.NY), "2026-12-23")
        # New York is still trading even though the next Korean day has started.
        now = datetime(2026, 12, 24, 19, 30, tzinfo=timezone.utc)
        self.assertEqual(m.cutoff(now, m.NY), "2026-12-23")

    def test_cap_uses_daily_shares(self):
        row = dict(date="2026-12-24", tradePrice=123, listedSharesCount=10000, accTradeVolume=80)
        self.assertEqual(m.bar("000001", row)["market_cap"], 1230000)
        self.assertIsNone(m.bar("000001", dict(row, accTradeVolume=0)))
        with self.assertRaises(RuntimeError):
            m.bar("000001", dict(row, tradePrice=-1))

    def test_missing_day_fails_before_publish(self):
        with patch.object(m, "history", return_value=[]), patch.object(m.time, "sleep"):
            with self.assertRaises(RuntimeError):
                m.collect(["000001"], {"2026-12-03"})

    def test_insert_does_not_overwrite(self):
        with patch.object(m, "request") as req, patch.dict(m.os.environ, {
            "SUPABASE_URL": "https://example.invalid", "SUPABASE_SERVICE_KEY": "test"
        }):
            req.return_value.content = b""
            m.insert("prices", [{}] * 501)
            self.assertEqual(req.call_count, 2)
            self.assertIn("ignore-duplicates", req.call_args.kwargs["headers"]["Prefer"])
            self.assertEqual(req.call_args.kwargs["params"]["on_conflict"], "stock_code,date")

    def test_calendar_does_not_need_an_index_or_use_a_live_bar(self):
        now = datetime(2026, 12, 29, 1, tzinfo=timezone.utc)
        rows = [dict(date=d, accTradeVolume=1, tradePrice=10, listedSharesCount=100)
                for d in ("2026-12-24", "2026-12-28", "2026-12-29")]
        with patch.object(m, "history", side_effect=[RuntimeError(), rows, rows]):
            self.assertEqual(m.stock_sessions(now, "2026-12-24"),
                             {"2026-12-24", "2026-12-28"})
        with patch.object(m, "history", side_effect=[rows, rows[:1], rows[:1]]):
            with self.assertRaisesRegex(RuntimeError, "session not confirmed"):
                m.stock_sessions(now, "2026-12-24")

    def test_delayed_domestic_feed_needs_a_matching_alternative(self):
        now = datetime(2026, 12, 29, 1, tzinfo=timezone.utc)
        old = {(date(2026, 12, 24) - timedelta(days=i)).isoformat(): 100 for i in range(60)}
        final = {"2026-12-24": 100, "2026-12-28": 101}
        with patch.object(m, "naver_closes", return_value=final), \
             patch.object(m, "yahoo_closes", return_value=old), \
             patch.object(m, "fdr_closes", return_value={**old, **final, "2026-12-29": 102}) as alt:
            self.assertEqual(m.index_closes("KS11", now), {**old, **final})
            alt.return_value["2026-12-28"] = 99
            with self.assertRaisesRegex(RuntimeError, "unconfirmed close"):
                m.index_closes("KS11", now)

    def test_one_bad_index_cannot_block_prices_refresh_or_other_indices(self):
        day, prev = "2026-12-28", "2026-12-24"
        codes = [str(i).zfill(6) for i in range(1001)]
        old = [dict(stock_code=c, price_date=prev, price=90, market_cap=900) for c in codes]
        new = [dict(stock_code=c, price_date=day, price=100, market_cap=1000) for c in codes]
        bars = {(c, day): dict(stock_code=c, date=day, close=100, market_cap=1000) for c in codes}
        saved, refreshed = {}, []

        def select(table, order, **kw):
            if table == "companies":
                return [{"stock_code": c} for c in codes]
            if table == "screener":
                return new if refreshed else old
            code = kw["index_code"].split(".")[1]
            return [dict(date=prev, close=90)] + saved.get(code, [])

        def index(code, now):
            if code == "KS11":
                raise RuntimeError("date not confirmed")
            return {prev: 90, day: 100}

        def insert(table, rows):
            key = "prices" if table == "prices" else rows[0]["index_code"]
            saved[key] = rows

        with patch.object(m, "select", side_effect=select), \
             patch.object(m, "stock_sessions", return_value={prev, day}), \
             patch.object(m, "load_prices", side_effect=[{}, bars]), \
             patch.object(m, "collect", return_value=(bars, [])), \
             patch.object(m, "db", side_effect=lambda path, **kw: refreshed.append(path)), \
             patch.object(m, "insert", side_effect=insert), \
             patch.object(m, "index_closes", side_effect=index):
            with self.assertRaisesRegex(RuntimeError, "KS11: date not confirmed"):
                m.run(apply=True)
        self.assertEqual(refreshed, ["rpc/refresh_screener"])
        self.assertEqual(set(saved), {"prices", "KQ11", "US500", "IXIC"})
        self.assertEqual(len(saved["prices"]), len(codes))

    def test_index_write_failure_is_local_and_reported_after_siblings_run(self):
        def write(code, now, apply, check):
            if code == "US500":
                raise RuntimeError("write failed")
            return {"2026-12-28"}

        with patch.object(m, "sync_prices", return_value={"2026-12-28"}), \
             patch.object(m, "sync_index", side_effect=write) as worker:
            with self.assertRaisesRegex(RuntimeError, "US500: write failed"):
                m.run(apply=True)
            self.assertEqual({call.args[0] for call in worker.call_args_list}, set(m.SYMBOLS))


if __name__ == "__main__":
    main()
