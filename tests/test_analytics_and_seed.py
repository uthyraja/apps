"""Tests for AnalyticsService, budget alerts, Matplotlib charts, exports, and seeder."""

from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from core.database import DatabaseRepository
from core.models import TOTAL_BUDGET_KEY, Transaction, current_month_iso, today_iso
from services.analytics import AnalyticsService, format_inr
from services.seeder import seed_sample_data


class TestAnalyticsAndSeeder(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmpdir.name) / "analytics.db"
        self.db = DatabaseRepository(self.db_path)
        self.analytics = AnalyticsService(self.db)

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def test_format_inr(self) -> None:
        self.assertEqual(format_inr(123456.5), "₹1,23,456.50")
        self.assertEqual(format_inr(485), "₹485.00")

    def test_budget_thresholds_colors_and_alerts(self) -> None:
        month = current_month_iso()
        today = today_iso()
        self.db.set_budget(TOTAL_BUDGET_KEY, 10000.0, month=month)
        self.db.set_budget("Food", 1000.0, month=month)       # will hit 85% -> yellow + warning_80
        self.db.set_budget("Fuel", 1000.0, month=month)       # will hit 110% -> red + exceeded_100
        self.db.set_budget("Groceries", 2000.0, month=month)  # will hit 50% -> green + ok

        self.db.add_transaction(Transaction(850.0, "Food", "UPI", today, "Swiggy"))
        self.db.add_transaction(Transaction(1100.0, "Fuel", "UPI", today, "Shell"))
        self.db.add_transaction(Transaction(1000.0, "Groceries", "UPI", today, "DMart"))

        self.assertEqual(self.analytics.get_today_spend(today), 2950.0)
        overall, per_cat = self.analytics.get_budget_overview(month)
        self.assertEqual(overall.spent_amount, 2950.0)
        self.assertEqual(overall.remaining_amount, 7050.0)
        self.assertEqual(overall.status_color, "green")

        by_cat = {s.category: s for s in per_cat}
        self.assertEqual(by_cat["Food"].status_color, "yellow")
        self.assertEqual(by_cat["Food"].alert_level, "warning_80")
        self.assertEqual(by_cat["Fuel"].status_color, "red")
        self.assertEqual(by_cat["Fuel"].alert_level, "exceeded_100")
        self.assertEqual(by_cat["Groceries"].status_color, "green")

        alerts = self.analytics.get_active_alerts(month)
        alert_cats = {a["category"] for a in alerts}
        self.assertEqual(alert_cats, {"Food", "Fuel"})

    def test_charts_exports_and_seeder_idempotency(self) -> None:
        added_first = seed_sample_data(self.db)
        self.assertGreaterEqual(added_first, 10)
        added_second = seed_sample_data(self.db)
        self.assertEqual(added_second, 0)

        txs = self.db.list_transactions()
        out_dir = Path(self.tmpdir.name) / "out"

        pie = self.analytics.generate_category_pie_chart(txs, out_dir / "pie.png")
        daily = self.analytics.generate_spending_trend_chart(txs, out_dir / "daily.png", mode="daily")
        budget_cmp = self.analytics.generate_budget_vs_actual_chart(out_dir / "budget.png")
        for img_path in (pie, daily, budget_cmp):
            self.assertTrue(img_path.exists())
            self.assertGreater(img_path.stat().st_size, 1000)

        csv_p = self.analytics.export_to_csv(txs, out_dir / "report.csv")
        xlsx_p = self.analytics.export_to_excel(txs, out_dir / "report.xlsx")
        pdf_p = self.analytics.export_to_pdf(txs, out_dir / "report.pdf")
        for exp_path in (csv_p, xlsx_p, pdf_p):
            self.assertTrue(exp_path.exists())
            self.assertGreater(exp_path.stat().st_size, 200)

    def test_cli_seed_only_flag(self) -> None:
        cli_db = Path(self.tmpdir.name) / "cli_seed.db"
        proc = subprocess.run(
            [sys.executable, "main.py", "--seed-only", "--db", str(cli_db)],
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertIn("Added", proc.stdout)
        repo = DatabaseRepository(cli_db)
        self.assertGreaterEqual(len(repo.list_transactions()), 10)

    def test_period_overview_and_category_filter(self) -> None:
        self.db.set_budget(TOTAL_BUDGET_KEY, 10000.0, month="2026-12")
        self.db.set_budget("Food", 2000.0, month="2026-12")
        self.db.add_transaction(Transaction(500.0, "Food", "UPI", "2026-11-15", "Zomato"))
        self.db.add_transaction(Transaction(300.0, "Groceries", "UPI", "2026-11-20", "DMart"))
        self.db.add_transaction(Transaction(700.0, "Food", "UPI", "2026-12-03", "Swiggy"))

        # Single current month returns only December
        dec_food = self.analytics.get_month_transactions("2026-12", category="Food")
        self.assertEqual([t.amount for t in dec_food], [700.0])

        # Custom 2-month period aggregates across Nov + Dec cleanly
        overall, per_cat = self.analytics.get_period_overview("2026-11-01", "2026-12-06")
        self.assertEqual(overall.spent_amount, 1500.0)
        self.assertEqual(overall.limit_amount, 20000.0)  # 2 months * 10000
        by_cat = {s.category: s for s in per_cat}
        self.assertEqual(by_cat["Food"].spent_amount, 1200.0)
        self.assertEqual(by_cat["Groceries"].spent_amount, 300.0)

        period_food = self.analytics.get_period_transactions("2026-11-01", "2026-12-06", category="Food")
        self.assertEqual(sorted(t.amount for t in period_food), [500.0, 700.0])


if __name__ == "__main__":
    unittest.main()
