from datetime import datetime, timezone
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


if __name__ == "__main__":
    main()
