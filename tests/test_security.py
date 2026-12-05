"""Security, privacy, and crash-resistance tests."""

from __future__ import annotations

import csv
import sqlite3
import tempfile
import unittest
from pathlib import Path

from core.database import DatabaseRepository
from core.models import Transaction
from core.security import (
    decrypt_secret,
    encrypt_secret,
    is_sensitive_otp_sms,
    sanitize_spreadsheet_cell,
    validate_amount,
)
from services.analytics import AnalyticsService, format_inr
from services.bill_ocr import BillOCRService
from services.sms_parser import DesktopSMSProvider, SMSParser


class TestSecurityAndHardening(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmpdir.name) / "secure.db"
        self.db = DatabaseRepository(self.db_path)

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def test_api_key_encrypted_at_rest_and_stripped_from_backup(self) -> None:
        secret = "AIzaSySecretTestKey123456"
        self.db.set_setting("gemini_api_key", secret)
        self.assertEqual(self.db.get_setting("gemini_api_key"), secret)

        # Raw SQLite row must NOT contain plaintext API key
        conn = sqlite3.connect(str(self.db_path))
        raw_val = conn.execute(
            "SELECT value FROM settings WHERE key = 'gemini_api_key'"
        ).fetchone()[0]
        conn.close()
        self.assertTrue(raw_val.startswith("enc:v1:"))
        self.assertNotIn(secret, raw_val)

        # Backup must strip API key completely
        backup_path = Path(self.tmpdir.name) / "backup.db"
        self.db.backup_database(backup_path)
        b_conn = sqlite3.connect(str(backup_path))
        row = b_conn.execute(
            "SELECT value FROM settings WHERE key = 'gemini_api_key'"
        ).fetchone()
        b_conn.close()
        self.assertIsNone(row)

    def test_secret_tamper_detection(self) -> None:
        key_dir = Path(self.tmpdir.name) / "keys"
        token = encrypt_secret("my-secret", key_dir)
        self.assertEqual(decrypt_secret(token, key_dir), "my-secret")
        tampered = token[:-4] + "AAAA"
        self.assertEqual(decrypt_secret(tampered, key_dir), "")

    def test_restore_rejects_triggers(self) -> None:
        evil_db = Path(self.tmpdir.name) / "evil.db"
        self.db.backup_database(evil_db)
        conn = sqlite3.connect(str(evil_db))
        conn.execute(
            """
            CREATE TRIGGER pwn_trigger AFTER INSERT ON transactions
            BEGIN
                DELETE FROM settings;
            END;
            """
        )
        conn.commit()
        conn.close()
        with self.assertRaises(ValueError):
            self.db.restore_database(evil_db)

    def test_otp_sms_blocked_from_parser_and_provider(self) -> None:
        otp_sms = "123456 is your OTP for Rs 5000 transaction. Do not share this OTP with anyone."
        self.assertTrue(is_sensitive_otp_sms(otp_sms))

        provider = DesktopSMSProvider(
            pasted_text=otp_sms + "\n\nICICI Acct XX4821 debited Rs 250 on 05-12-26 at Swiggy"
        )
        msgs = provider.fetch_messages()
        self.assertEqual(len(msgs), 1)
        self.assertNotIn("OTP", msgs[0])

        parser = SMSParser(gemini_api_key="dummy-key")
        parsed = parser.parse(otp_sms, use_gemini=True)
        self.assertIsNone(parsed.amount)
        self.assertEqual(parsed.raw_text, "")

    def test_csv_and_excel_formula_injection_sanitized(self) -> None:
        self.assertEqual(sanitize_spreadsheet_cell("=CMD|'/C calc'!A0"), "'=CMD|'/C calc'!A0")
        self.assertEqual(sanitize_spreadsheet_cell("+1+1"), "'+1+1")
        self.assertEqual(sanitize_spreadsheet_cell("@SUM(1,2)"), "'@SUM(1,2)")

        tx = Transaction(
            amount=100.0,
            category="Food",
            payment_mode="UPI",
            tx_date="2026-12-05",
            merchant="=HYPERLINK(\"http://evil\",\"Click\")",
            notes="+cmd",
        )
        self.db.add_transaction(tx)
        analytics = AnalyticsService(self.db)
        csv_path = Path(self.tmpdir.name) / "safe.csv"
        analytics.export_to_csv(self.db.list_transactions(), csv_path)
        with csv_path.open("r", encoding="utf-8") as handle:
            rows = list(csv.reader(handle))
        self.assertTrue(rows[1][2].startswith("'="))
        self.assertTrue(rows[1][11].startswith("'+"))

    def test_invalid_amounts_and_oversized_files_rejected(self) -> None:
        for bad in ("nan", "inf", "-50", "0", "999999999999"):
            with self.assertRaises(ValueError):
                validate_amount(bad)
        self.assertEqual(format_inr(float("nan")), "₹0.00")

        big_file = Path(self.tmpdir.name) / "huge.pdf"
        with big_file.open("wb") as handle:
            handle.seek(21 * 1024 * 1024)
            handle.write(b"\0")
        with self.assertRaises(ValueError):
            BillOCRService().parse_file(big_file, use_gemini=False)


if __name__ == "__main__":
    unittest.main()
