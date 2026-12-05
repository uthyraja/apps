"""Tests for Family Excel export, share helper, and .xlsx import."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from openpyxl import Workbook

from core.database import DatabaseRepository
from core.models import Transaction
from services.analytics import AnalyticsService


class TestFamilyExcelShareImport(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_a = DatabaseRepository(Path(self.tmpdir.name) / "member_a.db")
        self.db_b = DatabaseRepository(Path(self.tmpdir.name) / "member_b.db")
        self.analytics_a = AnalyticsService(self.db_a)
        self.analytics_b = AnalyticsService(self.db_b)

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def test_roundtrip_export_and_import_skips_duplicates(self) -> None:
        self.db_a.add_transaction(
            Transaction(
                amount=650.0,
                category="Groceries",
                payment_mode="UPI",
                tx_date="2026-12-05",
                merchant="BigBasket",
                notes="Fresh vegetables",
                tags=["kitchen"],
            )
        )
        self.db_a.add_transaction(
            Transaction(
                amount=1200.0,
                category="Fuel",
                payment_mode="Credit Card",
                tx_date="2026-12-04",
                merchant="Shell Fuel",
                account_last4="9104",
            )
        )

        xlsx_path = Path(self.tmpdir.name) / "family_share.xlsx"
        self.analytics_a.export_to_excel(self.db_a.list_transactions(), xlsx_path)

        # Member B imports Member A's shared Excel
        res1 = self.analytics_b.import_from_excel(xlsx_path, member_label="Mom")
        self.assertEqual(res1.added_count, 2)
        self.assertEqual(res1.skipped_duplicates, 0)
        self.assertEqual(res1.total_amount_added, 1850.0)

        imported = self.db_b.list_transactions()
        self.assertEqual(len(imported), 2)
        self.assertTrue(all("family-share" in tx.tags for tx in imported))

        # Re-importing the same Excel skips duplicates cleanly
        res2 = self.analytics_b.import_from_excel(xlsx_path, member_label="Mom")
        self.assertEqual(res2.added_count, 0)
        self.assertEqual(res2.skipped_duplicates, 2)

    def test_generic_excel_and_security_guards(self) -> None:
        generic_xlsx = Path(self.tmpdir.name) / "custom_family.xlsx"
        wb = Workbook()
        ws = wb.active
        ws.append(["Date", "Description", "Amount", "Mode", "Category"])
        ws.append(["05/12/2026", "Swiggy Instamart", "₹420.50", "UPI", ""])
        ws.append(["2026-12-05", "Bad Row", "not_a_number", "Cash", "Others"])
        ws.append(["2026-12-05", "=CMD|'evil'!A0", "150", "Cash", "Kids"])
        wb.save(generic_xlsx)

        res = self.analytics_b.import_from_excel(generic_xlsx)
        self.assertEqual(res.added_count, 2)
        self.assertEqual(res.skipped_invalid, 1)

        txs = self.db_b.list_transactions()
        categories = {tx.category for tx in txs}
        self.assertIn("Groceries", categories)  # Swiggy Instamart auto-categorized
        self.assertIn("Kids", categories)       # Custom family category added safely

        # Macro-enabled .xlsm must be rejected
        xlsm = Path(self.tmpdir.name) / "macros.xlsm"
        xlsm.write_bytes(b"dummy")
        with self.assertRaises(ValueError):
            self.analytics_b.import_from_excel(xlsm)


if __name__ == "__main__":
    unittest.main()
