from datetime import date, datetime, timedelta, timezone
from unittest import TestCase, main
from unittest.mock import patch, Mock
import market_sync as m


class Markets(TestCase):
    def setUp(self):
        # Don't emit GitHub warning annotations for simulated provider failures.
        output = patch("builtins.print")
        output.start()
        self.addCleanup(output.stop)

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

    @patch.dict(m.os.environ, {"GITHUB_ACTIONS": "false"})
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

    @patch.object(m, "matches_krx_bar", return_value=False)
    def test_listing_validates_cap_volume_and_rejects_partial_snapshot(self, fallback):
        day = "2026-12-28"
        csv = ("Code,Low,High,Close,Stocks,Marcap,Volume\n"
               "005930,100,150,120,10,1200,303\n"
               "000660,80,100,95,100,9500,202\n"
               "035420,81,101,88,200,17600,101\n")
        refs = {"005930": {day: 303}, "000660": {day: 202}}
        with patch.object(m, "request", return_value=Mock(content=csv.encode())) as req:
            got = m.listing_prices(m.REFERENCES, day, refs)
            fallback.assert_not_called()
            self.assertEqual(got["005930", day]["market_cap"], 1200)
            self.assertIn(day + ".csv", req.call_args.args[0])
            for bad in (csv.replace("303", "150"), csv.replace("1200", "120"),
                        csv.replace("035420", "005930"), csv.replace("101\n", "0\n")):
                req.return_value.content = bad.encode()
                with self.assertRaises(RuntimeError):
                    m.listing_prices(m.REFERENCES, day, refs)

    def test_latest_volume_mismatch_needs_two_matching_krx_bars(self):
        day = "2026-12-30"
        refs = {"005930": (120, 300), "000660": (95, 200), "035420": (88, 100)}
        volumes = {"005930": {day: 300}, "000660": {day: 250}, "035420": {day: 150}}
        with patch.object(m, "matches_krx_bar", side_effect=[RuntimeError(), True, True]) as alt:
            self.assertEqual(m.confirm_listing(day, refs, volumes)[1], 2)
            alt.assert_called_with("035420", day, 88, 100)
        with patch.object(m, "matches_krx_bar", side_effect=[False, True, False]):
            with self.assertRaisesRegex(RuntimeError, "unconfirmed"):
                m.confirm_listing(day, refs, volumes)

    def test_krx_reference_requires_final_same_day_price_and_volume(self):
        day = "2026-12-30"
        close = datetime(2026, 12, 30, 15, 30, tzinfo=m.KR).timestamp()
        meta = dict(symbol="005930.KS", currency="KRW", exchangeName="KSC", regularMarketTime=close)
        chart = dict(meta=meta, timestamp=[close - 6 * 3600],
                     indicators=dict(quote=[dict(close=[120], volume=[300])]))
        with patch.object(m, "request") as req:
            req.return_value.json.return_value = {"chart": {"result": [chart]}}
            self.assertTrue(m.matches_krx_bar("005930", day, 120, 300))
            self.assertFalse(m.matches_krx_bar("005930", day, 119, 300))
            self.assertFalse(m.matches_krx_bar("005930", day, 120, 299))
            self.assertFalse(m.matches_krx_bar("005930", "2026-12-29", 120, 300))
            meta["regularMarketTime"] = close - 60
            self.assertFalse(m.matches_krx_bar("005930", day, 120, 300))
            with self.assertRaisesRegex(RuntimeError, "wrong symbol"):
                m.matches_krx_bar("000660", day, 120, 300)

    def test_hosted_calendar_two_references_needed(self):
        now = datetime(2026, 12, 29, 1, tzinfo=timezone.utc)
        prev, due = "2026-12-24", "2026-12-28"
        with patch.object(m, "reference_volumes", side_effect=[
            {prev: 1, due: 2}, {prev: 5, due: 3}, RuntimeError("offline")
        ]):
            self.assertEqual(m.listing_calendar(now, prev)[0], {prev, due})
        with patch.object(m, "reference_volumes", side_effect=[
            {prev: 1, due: 2}, {prev: 5}, RuntimeError("offline")
        ]):
            with self.assertRaisesRegex(RuntimeError, "not confirmed"):
                m.listing_calendar(now, prev)

    @patch.dict(m.os.environ, {"GITHUB_ACTIONS": "true"})
    def test_hosted_write_refresh_and_check_without_daum(self):
        prev, due = "2026-12-24", "2026-12-28"
        codes = [str(i).zfill(6) for i in range(1001)]
        def sample(day):
            return {(c, day): dict(stock_code=c, date=day, close=120, market_cap=1200)
                    for c in codes}
        saved = sample(prev)
        refresh = []
        def select(table, order, **kw):
            if table == "companies":
                return [{"stock_code": c} for c in codes]
            if table == "prices":
                return [r for r in saved.values() if r["date"] == due]
            return [dict(stock_code=c, price_date=due if refresh else prev,
                         price=120, market_cap=1200) for c in codes]
        def insert(table, rows):
            self.assertEqual(table, "prices")
            self.assertEqual(rows, list(sample(due).values()))
            saved.update({(r["stock_code"], due): r for r in rows})
        with patch.object(m, "history", side_effect=AssertionError("Unexpected Daum request")), \
             patch.object(m, "select", side_effect=select), \
             patch.object(m, "listing_calendar", return_value=({prev, due}, {})), \
             patch.object(m, "listing_prices", side_effect=lambda cs, d, v: sample(d)), \
             patch.object(m, "load_prices", side_effect=lambda *args: saved.copy()), \
             patch.object(m, "insert", side_effect=insert) as write, \
             patch.object(m, "db", side_effect=lambda path, **kw: refresh.append(path)):
            m.sync_prices(None, True, False)
            m.sync_prices(None, False, True)
            self.assertEqual(refresh, ["rpc/refresh_screener"])
            write.assert_called_once()
            saved.pop((codes[0], due))
            with self.assertRaisesRegex(RuntimeError, "differs"):
                m.sync_prices(None, False, True)

    def test_repair_one_missing_bar_and_stale_screener_then_repeat(self):
        day = "2026-12-28"
        codes = ["005930", "000660"]
        rows = [dict(stock_code=c, date=day, close=10, market_cap=200) for c in codes]
        saved = rows[:1]
        scr = [dict(stock_code=c, price_date=day, price=10, market_cap=200) for c in codes]
        wrong = [scr[0], dict(scr[1], price=9)]
        expected = {(r["stock_code"], day): r for r in rows}
        with patch.object(m, "listing_prices", return_value=expected), \
             patch.object(m, "select", side_effect=lambda t, *a, **kw: saved if t == "prices" else scr), \
             patch.object(m, "insert", side_effect=lambda t, r: saved.extend(r)) as add, \
             patch.object(m, "db") as refresh:
            m.check_latest(codes, day, {}, wrong, repair=True)
            m.check_latest(codes, day, {}, scr, repair=True)
            add.assert_called_once_with("prices", [rows[1]])
            refresh.assert_called_once_with("rpc/refresh_screener", rows={})
            with self.assertRaisesRegex(RuntimeError, "stale screener"):
                m.check_latest(codes, day, {}, wrong, repair=False)
            saved[1] = dict(saved[1], close=99)
            with self.assertRaisesRegex(RuntimeError, "differs"):
                m.check_latest(codes, day, {}, scr, repair=True)
            self.assertEqual(add.call_count, 1)
            self.assertEqual(refresh.call_count, 1)

    def test_index_conflict_is_reported_without_replacing_close(self):
        day = "2026-12-28"
        with patch.object(m, "index_closes", return_value={day: 101}), \
             patch.object(m, "select", return_value=[dict(date=day, close=100)]), \
             patch.object(m, "insert") as insert:
            with self.assertRaisesRegex(RuntimeError, "index close mismatch"):
                m.sync_index("KS11", None, False, True)
            insert.assert_not_called()


if __name__ == "__main__":
    main()
