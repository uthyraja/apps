"""Tests for SQLite DatabaseRepository CRUD, duplicates, budgets, and backup/restore."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from core.database import DatabaseRepository
from core.models import TOTAL_BUDGET_KEY, LineItem, Transaction, TransactionFilter


class TestDatabaseRepository(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmpdir.name) / "test_expenses.db"
        self.db = DatabaseRepository(self.db_path)

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def test_default_categories_seeded(self) -> None:
        names = [c.name for c in self.db.list_categories()]
        for expected in ("Food", "Groceries", "Fuel", "Utilities", "Shopping", "Travel", "Medical", "Entertainment", "Others"):
            self.assertIn(expected, names)

    def test_transaction_crud_and_filters(self) -> None:
        tx = Transaction(
            amount=485.50,
            category="Food",
            payment_mode="UPI",
            tx_date="2026-12-05",
            merchant="Swiggy",
            notes="Dinner order",
            is_recurring=False,
            source="sms",
            account_last4="4821",
            tags=["dinner", "weekend"],
            tax_amount=23.0,
            line_items=[LineItem(description="Biryani", quantity=1, unit_price=462.5, total_price=462.5)],
        )
        tx_id = self.db.add_transaction(tx)
        fetched = self.db.get_transaction(tx_id)
        self.assertIsNotNone(fetched)
        self.assertEqual(fetched.merchant, "Swiggy")
        self.assertEqual(fetched.amount, 485.50)
        self.assertEqual(len(fetched.line_items), 1)
        self.assertEqual(fetched.tags, ["dinner", "weekend"])

        # Filter by category, mode, search, and tag
        self.assertEqual(len(self.db.list_transactions(TransactionFilter(category="Food"))), 1)
        self.assertEqual(len(self.db.list_transactions(TransactionFilter(category="Fuel"))), 0)
        self.assertEqual(len(self.db.list_transactions(TransactionFilter(payment_mode="UPI"))), 1)
        self.assertEqual(len(self.db.list_transactions(TransactionFilter(search_text="Swig"))), 1)
        self.assertEqual(len(self.db.list_transactions(TransactionFilter(tag="weekend"))), 1)

        # Update
        fetched.amount = 510.00
        fetched.notes = "Updated dinner"
        self.assertTrue(self.db.update_transaction(fetched))
        updated = self.db.get_transaction(tx_id)
        self.assertEqual(updated.amount, 510.00)
        self.assertEqual(updated.notes, "Updated dinner")

        # Delete
        self.assertTrue(self.db.delete_transaction(tx_id))
        self.assertIsNone(self.db.get_transaction(tx_id))

    def test_duplicate_detection(self) -> None:
        self.db.add_transaction(
            Transaction(
                amount=1200.00,
                category="Fuel",
                payment_mode="UPI",
                tx_date="2026-12-03",
                merchant="HPCL PETROL PUMP",
            )
        )
        exact = self.db.find_duplicate_transactions(1200.00, "2026-12-03", "  hpcl petrol pump ")
        self.assertEqual(len(exact), 1)

        partial = self.db.find_duplicate_transactions(1200.00, "2026-12-03", "HPCL")
        self.assertEqual(len(partial), 1)

        different_amt = self.db.find_duplicate_transactions(1250.00, "2026-12-03", "HPCL PETROL PUMP")
        self.assertEqual(len(different_amt), 0)

    def test_custom_categories_rules_and_budgets(self) -> None:
        self.db.add_category("Pets", icon="paw", color_hex="#795548")
        names = [c.name for c in self.db.list_categories()]
        self.assertIn("Pets", names)
        self.assertTrue(self.db.delete_category("Pets"))
        self.assertFalse(self.db.delete_category("Food"))  # default cannot be deleted

        self.db.add_merchant_rule("local kirana", "Groceries")
        self.assertEqual(self.db.list_merchant_rules().get("local kirana"), "Groceries")

        self.db.set_budget(TOTAL_BUDGET_KEY, 45000.0, month="2026-12")
        self.db.set_budget("Food", 7500.0, month="2026-12")
        self.assertEqual(self.db.get_budget(TOTAL_BUDGET_KEY, month="2026-12"), 45000.0)
        self.assertEqual(self.db.get_budget("Food", month="2026-12"), 7500.0)
        # Future month inherits updated default template
        self.assertEqual(self.db.get_budget("Food", month="2027-01"), 7500.0)

    def test_backup_and_restore(self) -> None:
        self.db.add_transaction(
            Transaction(amount=999.0, category="Shopping", payment_mode="Cash", tx_date="2026-12-05", merchant="Croma")
        )
        backup_file = Path(self.tmpdir.name) / "backup.db"
        self.db.backup_database(backup_file)
        self.assertTrue(backup_file.exists())

        # Modify current DB then restore
        txs = self.db.list_transactions()
        self.db.delete_transaction(txs[0].id)
        self.assertEqual(len(self.db.list_transactions()), 0)

        self.db.restore_database(backup_file)
        restored = self.db.list_transactions()
        self.assertEqual(len(restored), 1)
        self.assertEqual(restored[0].merchant, "Croma")

        bad_file = Path(self.tmpdir.name) / "bad.db"
        bad_file.write_text("not a sqlite database", encoding="utf-8")
        with self.assertRaises(Exception):
            self.db.restore_database(bad_file)


if __name__ == "__main__":
    unittest.main()
