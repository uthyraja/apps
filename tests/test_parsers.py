"""Tests for Indian SMS parser, SMS providers, smart categorizer, and Bill OCR."""

from __future__ import annotations

from datetime import date
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from core.database import DatabaseRepository
from services.analytics import AnalyticsService
from services.bill_ocr import BillOCRService
from services.categorizer import auto_categorize_merchant
from services.sms_parser import (
    AndroidSMSProvider,
    DesktopSMSProvider,
    SMSMessage,
    SMSParser,
    get_months_window_start,
    is_credit_only_sms,
    resolve_sms_sync_months,
    sync_android_sms_for_months,
)


class TestParsersAndCategorizer(unittest.TestCase):
    def test_smart_auto_categorization(self) -> None:
        self.assertEqual(auto_categorize_merchant("SWIGGY INDIA"), "Food")
        self.assertEqual(auto_categorize_merchant("BESCOM Electricity"), "Utilities")
        self.assertEqual(auto_categorize_merchant("HPCL Petrol Pump"), "Fuel")
        self.assertEqual(auto_categorize_merchant("Apollo Pharmacy"), "Medical")
        self.assertEqual(
            auto_categorize_merchant("Blue Tokai Coffee", custom_rules={"blue tokai": "Food"}),
            "Food",
        )

    def test_indian_sms_parsing(self) -> None:
        parser = SMSParser()

        icici = "ICICI Bank Acct XX4821 debited for Rs 485.00 on 05-12-26; SWIGGY credited. Info: UPI/432198/SWIGGY."
        res1 = parser.parse(icici, use_gemini=False)
        self.assertEqual(res1.amount, 485.00)
        self.assertIn("SWIGGY", res1.merchant.upper())
        self.assertEqual(res1.tx_date, "2026-12-05")
        self.assertEqual(res1.account_last4, "4821")
        self.assertEqual(res1.payment_mode, "UPI")
        self.assertEqual(res1.suggested_category, "Food")

        hdfc = "HDFC Bank: Rs 2,450.00 spent on Credit Card ending 9104 at BIGBASKET BANGALORE on 04-Dec-2026."
        res2 = parser.parse(hdfc, use_gemini=False)
        self.assertEqual(res2.amount, 2450.00)
        self.assertIn("BIGBASKET", res2.merchant.upper())
        self.assertEqual(res2.tx_date, "2026-12-04")
        self.assertEqual(res2.account_last4, "9104")
        self.assertEqual(res2.payment_mode, "Credit Card")
        self.assertEqual(res2.suggested_category, "Groceries")

        sbi = "Dear UPI user A/C X3319 debited by Rs. 1,200.00 on date 03/12/26 trf to HPCL PETROL PUMP Refno 434011."
        res3 = parser.parse(sbi, use_gemini=False)
        self.assertEqual(res3.amount, 1200.00)
        self.assertIn("HPCL", res3.merchant.upper())
        self.assertEqual(res3.tx_date, "2026-12-03")
        self.assertEqual(res3.account_last4, "3319")
        self.assertEqual(res3.suggested_category, "Fuel")

    def test_desktop_and_android_sms_providers(self) -> None:
        pasted = "ICICI Acct XX1111 debited Rs 100 on 05-12-26 at Zomato\n\nHDFC Card XX2222 spent Rs 250 on 05-12-26 at Shell"
        desktop = DesktopSMSProvider(pasted_text=pasted)
        self.assertEqual(len(desktop.fetch_messages()), 2)

        with tempfile.TemporaryDirectory() as tmpdir:
            csv_path = Path(tmpdir) / "sms.csv"
            csv_path.write_text("sender,body\nHDFC,Rs 500 spent at Uber on 05-12-26\n", encoding="utf-8")
            csv_provider = DesktopSMSProvider(file_path=csv_path)
            msgs = csv_provider.fetch_messages()
            self.assertEqual(len(msgs), 1)
            self.assertIn("Uber", msgs[0])

        with self.assertRaises(RuntimeError):
            AndroidSMSProvider().fetch_messages()

    def test_bill_text_and_pdf_ocr_fallback(self) -> None:
        ocr = BillOCRService()
        receipt_text = """
        APOLLO PHARMACY
        Date: 2026-12-04
        Paracetamol 650mg 2 x 30.00 60.00
        Vitamin D3 Capsules 420.00
        CGST: 24.00
        SGST: 24.00
        Grand Total: Rs 528.00
        """
        parsed = ocr.parse_receipt_text(receipt_text)
        self.assertEqual(parsed.merchant, "APOLLO PHARMACY")
        self.assertEqual(parsed.tx_date, "2026-12-04")
        self.assertEqual(parsed.tax_amount, 48.00)
        self.assertEqual(parsed.grand_total, 528.00)
        self.assertEqual(parsed.suggested_category, "Medical")
        self.assertGreaterEqual(len(parsed.line_items), 2)

        # End-to-end PDF bill parsing using reportlab + pypdf
        from reportlab.pdfgen import canvas

        with tempfile.TemporaryDirectory() as tmpdir:
            pdf_path = Path(tmpdir) / "bill.pdf"
            c = canvas.Canvas(str(pdf_path))
            c.drawString(72, 760, "DMART SUPERMARKET")
            c.drawString(72, 740, "Date: 2026-12-05")
            c.drawString(72, 710, "Rice 5kg 450.00")
            c.drawString(72, 690, "GST: 25.00")
            c.drawString(72, 660, "Grand Total: Rs 475.00")
            c.save()

            pdf_parsed = ocr.parse_file(pdf_path, use_gemini=False)
            self.assertEqual(pdf_parsed.parser_used, "pypdf")
            self.assertEqual(pdf_parsed.grand_total, 475.00)
            self.assertEqual(pdf_parsed.tax_amount, 25.00)
            self.assertEqual(pdf_parsed.suggested_category, "Groceries")

    def test_gemini_fallback_mocked(self) -> None:
        fake_response = MagicMock()
        fake_response.text = (
            '{"amount": 649.0, "merchant": "Netflix India", "tx_date": "2026-12-05", '
            '"account_last4": "9104", "payment_mode": "Credit Card", "category": "Entertainment"}'
        )
        fake_client = MagicMock()
        fake_client.models.generate_content.return_value = fake_response

        fake_genai = types.ModuleType("google.genai")
        fake_genai.Client = MagicMock(return_value=fake_client)
        fake_google = types.ModuleType("google")
        fake_google.genai = fake_genai

        with patch.dict(sys.modules, {"google": fake_google, "google.genai": fake_genai}):
            parser = SMSParser(gemini_api_key="test-key")
            # Ambiguous text where regex cannot find merchant/amount reliably
            parsed = parser.parse("Your monthly streaming charge succeeded.", use_gemini=True)
            self.assertEqual(parsed.parser_used, "gemini")
            self.assertEqual(parsed.amount, 649.0)
            self.assertEqual(parsed.merchant, "Netflix India")
            self.assertEqual(parsed.suggested_category, "Entertainment")

    def test_two_month_sms_window_credit_filter_and_sync(self) -> None:
        self.assertEqual(get_months_window_start(2, date(2026, 12, 6)), date(2026, 11, 1))
        self.assertEqual(get_months_window_start(2, date(2026, 1, 15)), date(2025, 12, 1))

        self.assertTrue(is_credit_only_sms("Your A/c XX1234 is credited with INR 50,000.00 by Salary."))
        self.assertFalse(is_credit_only_sms("ICICI Bank Acct XX4821 debited for Rs 485.00; SWIGGY credited."))

        parser = SMSParser()
        # Message without explicit date should use SMS inbox received_date fallback
        parsed = parser.parse("Paid Rs 320.00 to Zomato via UPI", use_gemini=False, fallback_date="2026-11-18")
        self.assertEqual(parsed.amount, 320.00)
        self.assertEqual(parsed.tx_date, "2026-11-18")
        self.assertEqual(parsed.suggested_category, "Food")

        with tempfile.TemporaryDirectory() as tmpdir:
            db = DatabaseRepository(Path(tmpdir) / "sms_sync.db")
            mock_provider = MagicMock(spec=AndroidSMSProvider)
            mock_provider.fetch_sms_items.return_value = [
                SMSMessage(body="Paid Rs 320.00 to Zomato via UPI", received_date="2026-11-18"),
                SMSMessage(body="HDFC Bank: Rs 1,500.00 spent on Credit Card ending 9104 at BIGBASKET on 02-12-2026."),
                SMSMessage(body="Your A/c XX1234 is credited with INR 50,000.00"),
            ]
            with patch("services.sms_parser.get_sms_provider", return_value=mock_provider):
                scanned, added, skipped = sync_android_sms_for_months(db, months_back=2)
                self.assertEqual((scanned, added, skipped), (3, 2, 0))
                # Running again skips duplicates cleanly
                scanned2, added2, skipped2 = sync_android_sms_for_months(db, months_back=2)
                self.assertEqual((scanned2, added2, skipped2), (3, 0, 2))

    def test_first_sync_2m_then_1m_category_modify_no_duplicate_and_month_filter(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            db = DatabaseRepository(Path(tmpdir) / "sync_window.db")
            analytics = AnalyticsService(db)
            self.assertEqual(resolve_sms_sync_months(db), 2)

            mock_provider = MagicMock(spec=AndroidSMSProvider)
            # Permission denied should keep first-time 2-month window intact
            mock_provider.fetch_sms_items.side_effect = PermissionError("Denied")
            with patch("services.sms_parser.get_sms_provider", return_value=mock_provider):
                with self.assertRaises(PermissionError):
                    sync_android_sms_for_months(db)
            self.assertEqual(resolve_sms_sync_months(db), 2)

            # First successful sync uses 2 months, then switches to 1 month permanently
            mock_provider.fetch_sms_items.side_effect = None
            sms_nov = SMSMessage(
                body="Paid Rs 420.00 to Zomato on 15-11-2026 via UPI",
                received_date="2026-11-15",
            )
            sms_dec_merchant = SMSMessage(
                body="ICICI Bank Acct XX4821 debited for Rs 799.00 on 03-12-2026; UNKNOWN SHOP credited.",
                received_date="2026-12-03",
            )
            mock_provider.fetch_sms_items.return_value = [sms_nov, sms_dec_merchant]
            added_txs = []
            with patch("services.sms_parser.get_sms_provider", return_value=mock_provider):
                scanned, added, skipped = sync_android_sms_for_months(db, added_txs=added_txs)

            mock_provider.fetch_sms_items.assert_called_with(limit=300, months_back=2)
            self.assertEqual((scanned, added, skipped), (2, 2, 0))
            self.assertEqual(len(added_txs), 2)
            self.assertEqual(resolve_sms_sync_months(db), 1)

            # Modify category of December synced item; verify rule + updated category persisted
            dec_tx = next(t for t in added_txs if t.tx_date == "2026-12-03")
            updated = db.update_transaction_category(dec_tx.id, "Groceries", save_merchant_rule=True)
            self.assertIsNotNone(updated)
            self.assertEqual(updated.category, "Groceries")

            # Subsequent sync calls provider with months_back=1 and does NOT duplicate or reset category
            sms_dec_new = SMSMessage(
                body="Paid Rs 250.00 to Swiggy on 04-12-2026 via UPI",
                received_date="2026-12-04",
            )
            mock_provider.fetch_sms_items.return_value = [sms_dec_merchant, sms_dec_new]
            with patch("services.sms_parser.get_sms_provider", return_value=mock_provider):
                scanned2, added2, skipped2 = sync_android_sms_for_months(db)

            mock_provider.fetch_sms_items.assert_called_with(limit=300, months_back=1)
            self.assertEqual((scanned2, added2, skipped2), (2, 1, 1))
            self.assertEqual(db.get_transaction(dec_tx.id).category, "Groceries")

            # Current-month category filter returns ONLY that category in the target month
            dec_groceries = analytics.get_month_transactions("2026-12", category="Groceries")
            dec_food = analytics.get_month_transactions("2026-12", category="Food")
            self.assertEqual([t.amount for t in dec_groceries], [799.00])
            self.assertEqual([t.amount for t in dec_food], [250.00])


if __name__ == "__main__":
    unittest.main()
