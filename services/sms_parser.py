"""Bank/UPI SMS provider abstraction and Indian SMS parser with Gemini fallback."""

from __future__ import annotations

import csv
import json
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Iterable, Mapping

from core.models import PAYMENT_MODES, ParsedSMS, today_iso
from core.platform_bridge import has_android_permission, is_android, request_android_permissions
from core.security import (
    MAX_SMS_FILE_BYTES,
    is_sensitive_otp_sms,
    sanitize_text,
    validate_amount,
    validate_iso_date,
    validate_upload_file,
)
from services.categorizer import auto_categorize_merchant


@dataclass(slots=True)
class SMSMessage:
    """Raw SMS message paired with optional inbox received date (YYYY-MM-DD)."""

    body: str
    received_date: str = ""


def get_months_window_start(months_back: int = 2, ref_date: date | None = None) -> date:
    """Return the 1st day of the window covering `months_back` calendar months.

    Example: on 2026-12-06 with months_back=2, returns 2026-11-01 (current + previous month).
    """
    ref = ref_date or date.today()
    offset = max(0, int(months_back) - 1)
    total_months = (ref.year * 12 + (ref.month - 1)) - offset
    year, zero_month = divmod(total_months, 12)
    return date(year, zero_month + 1, 1)


def is_credit_only_sms(text: str) -> bool:
    """Return True for incoming credit/deposit SMS that are not expense debits."""
    lower = (text or "").lower()
    if not lower:
        return False
    has_debit_kw = any(
        kw in lower
        for kw in ("debited", "spent", "paid", "purchase", "withdrawn", "trf to", "sent to")
    )
    if has_debit_kw:
        return False
    return bool(
        re.search(
            r"\b(?:is|has\s+been|got)\s+credited\b|\bcredited\s+(?:to|with|by)\b|\breceived\s+(?:rs\.?|inr|₹)|\bdeposited\b",
            lower,
        )
    )


class SMSProvider(ABC):
    """Abstract SMS source interface.

    Desktop implementations read pasted text or CSV exports; Android implementations
    read `android.provider.Telephony.Sms` via Pyjnius.
    """

    @abstractmethod
    def fetch_messages(self, limit: int = 50) -> list[str]:
        """Return raw SMS message strings."""

    def fetch_sms_items(self, limit: int = 300, months_back: int = 2) -> list[SMSMessage]:
        """Return SMSMessage entries with optional received_date metadata."""
        return [SMSMessage(body=m) for m in self.fetch_messages(limit=limit)]


class DesktopSMSProvider(SMSProvider):
    """Desktop SMS provider supporting pasted text blocks or CSV/TXT files."""

    def __init__(
        self,
        pasted_text: str = "",
        file_path: str | Path | None = None,
    ) -> None:
        self.pasted_text = pasted_text
        self.file_path = Path(file_path) if file_path else None

    def fetch_messages(self, limit: int = 50) -> list[str]:
        messages: list[str] = []

        if self.pasted_text.strip():
            # Split multi-SMS pastes separated by blank lines or '---'
            chunks = re.split(r"(?:\r?\n\s*\r?\n|\r?\n-{3,}\r?\n)", self.pasted_text.strip())
            messages.extend(chunk.strip() for chunk in chunks if chunk.strip())

        if self.file_path and self.file_path.exists():
            safe_path = validate_upload_file(self.file_path, max_bytes=MAX_SMS_FILE_BYTES)
            suffix = safe_path.suffix.lower()
            if suffix == ".csv":
                with safe_path.open("r", encoding="utf-8", errors="ignore") as handle:
                    reader = csv.DictReader(handle)
                    if reader.fieldnames:
                        candidate_cols = [
                            col
                            for col in reader.fieldnames
                            if col.lower() in {"body", "message", "sms", "text", "content"}
                        ]
                        col_name = candidate_cols[0] if candidate_cols else reader.fieldnames[-1]
                        for row in reader:
                            val = (row.get(col_name) or "").strip()
                            if val and not is_sensitive_otp_sms(val):
                                messages.append(val)
            else:
                text = safe_path.read_text(encoding="utf-8", errors="ignore")
                chunks = re.split(r"(?:\r?\n\s*\r?\n|\r?\n-{3,}\r?\n)", text.strip())
                messages.extend(
                    chunk.strip()
                    for chunk in chunks
                    if chunk.strip() and not is_sensitive_otp_sms(chunk)
                )

        return [m for m in messages if not is_sensitive_otp_sms(m)][:limit]


class AndroidSMSProvider(SMSProvider):
    """Android SMS inbox provider using Pyjnius and android.provider.Telephony.Sms."""

    _EXPENSE_KEYWORDS: tuple[str, ...] = (
        "debited",
        "spent",
        "paid",
        "upi",
        "inr",
        "rs.",
        "rs ",
        "₹",
    )

    def fetch_messages(self, limit: int = 300, months_back: int = 2) -> list[str]:
        return [item.body for item in self.fetch_sms_items(limit=limit, months_back=months_back)]

    def fetch_sms_items(self, limit: int = 300, months_back: int = 2) -> list[SMSMessage]:
        if not is_android():
            raise RuntimeError(
                "AndroidSMSProvider requires an Android runtime (Pyjnius + READ_SMS permission)."
            )

        if not has_android_permission("android.permission.READ_SMS"):
            request_android_permissions(["android.permission.READ_SMS"])
            raise PermissionError(
                "SMS permission is required. Tap Allow on the prompt (or enable Restricted Settings in App Info), then tap Sync again."
            )

        start_dt = get_months_window_start(months_back=months_back)
        start_epoch_ms = int(datetime.combine(start_dt, datetime.min.time()).timestamp() * 1000)

        try:
            from jnius import autoclass  # type: ignore

            PythonActivity = autoclass("org.kivy.android.PythonActivity")
            Uri = autoclass("android.net.Uri")
            activity = PythonActivity.mActivity
            resolver = activity.getContentResolver()
            uri = Uri.parse("content://sms/inbox")

            projection = ["address", "body", "date"]
            cursor = resolver.query(
                uri,
                projection,
                "date >= ?",
                [str(start_epoch_ms)],
                "date DESC",
            )
        except Exception as exc:
            raise RuntimeError(
                "Unable to read SMS inbox. Please grant SMS permission in Android Settings."
            ) from exc

        results: list[SMSMessage] = []
        if cursor is None:
            return results
        try:
            body_idx = cursor.getColumnIndex("body")
            date_idx = cursor.getColumnIndex("date")
            while cursor.moveToNext() and len(results) < limit:
                body = cursor.getString(body_idx)
                if not body:
                    continue
                body_str = str(body).strip()
                if is_sensitive_otp_sms(body_str) or is_credit_only_sms(body_str):
                    continue
                lower = body_str.lower()
                if any(kw in lower for kw in self._EXPENSE_KEYWORDS):
                    rx_date = ""
                    if date_idx >= 0:
                        try:
                            ts_ms = int(cursor.getLong(date_idx))
                            rx_date = datetime.fromtimestamp(ts_ms / 1000.0).date().isoformat()
                        except Exception:
                            rx_date = ""
                    results.append(SMSMessage(body=body_str, received_date=rx_date))
        finally:
            cursor.close()
        return results


def get_sms_provider(
    pasted_text: str = "",
    file_path: str | Path | None = None,
    prefer_android_inbox: bool = False,
) -> SMSProvider:
    """Factory returning AndroidSMSProvider on device when requested, else DesktopSMSProvider."""
    if prefer_android_inbox and is_android():
        return AndroidSMSProvider()
    return DesktopSMSProvider(pasted_text=pasted_text, file_path=file_path)


class SMSParser:
    """Parses Indian bank/UPI SMS alerts into structured expense fields.

    Uses deterministic offline regex patterns first and optionally delegates to
    Google Gemini (`gemini-2.5-flash`) when API key is configured and regex
    confidence is incomplete.
    """

    _AMOUNT_PATTERNS: tuple[re.Pattern[str], ...] = (
        re.compile(
            r"(?:rs\.?|inr|₹)\s*([0-9][0-9,]*(?:\.[0-9]{1,2})?)",
            re.IGNORECASE,
        ),
        re.compile(
            r"(?:debited\s+(?:by|for|with)?|spent|paid|amount\s*[:\-]?)\s*(?:rs\.?|inr|₹)?\s*([0-9][0-9,]*(?:\.[0-9]{1,2})?)",
            re.IGNORECASE,
        ),
    )

    _ACCOUNT_PATTERNS: tuple[re.Pattern[str], ...] = (
        re.compile(
            r"(?:a/c|acct|account|card)\s*(?:no\.?|ending(?:\s+with)?|number)?\s*(?:is\s*)?(?:[xX*•]+)?(\d{4})\b",
            re.IGNORECASE,
        ),
        re.compile(r"\b[xX*•]{2,}(\d{4})\b"),
        re.compile(r"ending\s+(?:in\s+|with\s+)?(\d{4})\b", re.IGNORECASE),
    )

    _DATE_PATTERNS: tuple[tuple[re.Pattern[str], tuple[str, ...]], ...] = (
        (
            re.compile(r"\b(\d{4}-\d{2}-\d{2})\b"),
            ("%Y-%m-%d",),
        ),
        (
            re.compile(r"\b(\d{1,2}[-/][A-Za-z]{3}[-/]\d{2,4})\b"),
            ("%d-%b-%y", "%d-%b-%Y", "%d/%b/%y", "%d/%b/%Y"),
        ),
        (
            re.compile(r"\b(\d{1,2}\s+[A-Za-z]{3}\s+\d{2,4})\b"),
            ("%d %b %y", "%d %b %Y"),
        ),
        (
            re.compile(r"\b(\d{1,2}[-/]\d{1,2}[-/]\d{2,4})\b"),
            ("%d-%m-%y", "%d-%m-%Y", "%d/%m/%y", "%d/%m/%Y"),
        ),
    )

    _MERCHANT_PATTERNS: tuple[re.Pattern[str], ...] = (
        # e.g. "Info: UPI/12345/SWIGGY" or "Info: BIL*SWIGGY" or "Info: VPA ..."
        re.compile(
            r"Info\s*[:\-]\s*(?:UPI/[0-9]+/|VPS/|IPS/|BIL\*|MMT/)?([A-Za-z0-9 &._@-]{2,40}?)(?:\s*(?:\.|,|on\b|ref\b|avl\b|bal\b|not\b|$))",
            re.IGNORECASE,
        ),
        # e.g. "trf to ZOMATO Refno ..."
        re.compile(
            r"(?:trf\s+to|transferred\s+to|paid\s+to|sent\s+to)\s+([A-Za-z0-9 &._@-]{2,40}?)(?:\s+(?:on|via|ref|refno|upi|from|using|avbl|avl|bal)\b|\.|,|$)",
            re.IGNORECASE,
        ),
        # e.g. "at AMAZON PAY INDIA on 05-12-26"
        re.compile(
            r"\bat\s+([A-Za-z0-9 &._*-]{2,40}?)(?:\s+(?:on|using|via|for|avbl|avl|bal|not|if)\b|\.|,|$)",
            re.IGNORECASE,
        ),
        # e.g. "VPA swiggy@icici" -> merchant part before @
        re.compile(r"\bVPA\s+([A-Za-z0-9._-]+)@[A-Za-z0-9._-]+", re.IGNORECASE),
        # e.g. "to Swiggy via UPI"
        re.compile(
            r"\bto\s+([A-Za-z0-9 &._@-]{2,35}?)(?:\s+(?:via|using|on|ref|upi)\b|\.|,|$)",
            re.IGNORECASE,
        ),
    )

    def __init__(
        self,
        gemini_api_key: str = "",
        custom_rules: Mapping[str, str] | None = None,
        available_categories: list[str] | None = None,
    ) -> None:
        self.gemini_api_key = (gemini_api_key or "").strip()
        self.custom_rules = custom_rules or {}
        self.available_categories = available_categories

    def parse(
        self,
        sms_text: str,
        use_gemini: bool = True,
        fallback_date: str | None = None,
    ) -> ParsedSMS:
        """Parse a single SMS string using regex first, with optional Gemini fallback."""
        cleaned = " ".join((sms_text or "").strip().split())
        if not cleaned or is_sensitive_otp_sms(cleaned) or is_credit_only_sms(cleaned):
            return ParsedSMS(raw_text="", tx_date=fallback_date or today_iso(), confidence=0.0)

        parsed = self._parse_with_regex(cleaned, fallback_date=fallback_date)

        if (
            use_gemini
            and self.gemini_api_key
            and (parsed.amount is None or not parsed.merchant or parsed.confidence < 0.7)
        ):
            ai_parsed = self._parse_with_gemini(cleaned, fallback_date=fallback_date)
            if ai_parsed is not None:
                return ai_parsed

        return parsed

    def parse_batch(self, messages: Iterable[str], use_gemini: bool = True) -> list[ParsedSMS]:
        """Parse multiple SMS messages."""
        return [self.parse(msg, use_gemini=use_gemini) for msg in messages if msg.strip()]

    def parse_items(
        self,
        items: Iterable[SMSMessage],
        use_gemini: bool = True,
    ) -> list[ParsedSMS]:
        """Parse SMSMessage objects, preserving inbox received_date when body omits date."""
        return [
            self.parse(
                item.body,
                use_gemini=use_gemini,
                fallback_date=item.received_date or None,
            )
            for item in items
            if item.body.strip()
        ]

    def _parse_with_regex(self, text: str, fallback_date: str | None = None) -> ParsedSMS:
        amount = self._extract_amount(text)
        account_last4 = self._extract_account_last4(text)
        tx_date = self._extract_date(text, fallback_date=fallback_date)
        payment_mode = self._detect_payment_mode(text)
        merchant = self._extract_merchant(text)

        # Clean merchant if it looks like a VPA handle e.g. swiggy@okicici
        if "@" in merchant:
            vpa_user = merchant.split("@", 1)[0]
            if vpa_user:
                merchant = vpa_user.replace(".", " ").replace("_", " ").title()

        suggested_category = auto_categorize_merchant(
            merchant=merchant,
            raw_text=text,
            custom_rules=self.custom_rules,
            available_categories=self.available_categories,
        )

        confidence = 0.0
        if amount is not None:
            confidence += 0.45
        if merchant:
            confidence += 0.30
        if account_last4:
            confidence += 0.15
        if tx_date:
            confidence += 0.10

        return ParsedSMS(
            amount=amount,
            merchant=merchant,
            tx_date=tx_date or today_iso(),
            account_last4=account_last4,
            payment_mode=payment_mode,
            suggested_category=suggested_category,
            raw_text=text,
            confidence=round(confidence, 2),
            parser_used="regex",
        )

    def _extract_amount(self, text: str) -> float | None:
        for pattern in self._AMOUNT_PATTERNS:
            match = pattern.search(text)
            if match:
                raw_num = match.group(1).replace(",", "")
                try:
                    val = round(float(raw_num), 2)
                    if val > 0:
                        return val
                except ValueError:
                    continue
        return None

    def _extract_account_last4(self, text: str) -> str:
        for pattern in self._ACCOUNT_PATTERNS:
            match = pattern.search(text)
            if match:
                return match.group(1)
        return ""

    def _extract_date(self, text: str, fallback_date: str | None = None) -> str:
        for pattern, formats in self._DATE_PATTERNS:
            match = pattern.search(text)
            if not match:
                continue
            token = match.group(1).strip()
            for fmt in formats:
                try:
                    dt = datetime.strptime(token, fmt)
                    return dt.date().isoformat()
                except ValueError:
                    continue
        return fallback_date or today_iso()

    def _detect_payment_mode(self, text: str) -> str:
        lower = text.lower()
        if "credit card" in lower or "cc " in lower or "card xx" in lower or "card ending" in lower:
            if "debit" not in lower:
                return "Credit Card"
        if "debit card" in lower or "atm" in lower or "pos" in lower:
            return "Debit Card"
        if "netbanking" in lower or "neft" in lower or "imps" in lower or "rtgs" in lower:
            if "upi" not in lower:
                return "NetBanking"
        if "upi" in lower or "gpay" in lower or "phonepe" in lower or "paytm" in lower or "@" in lower:
            return "UPI"
        if "cash" in lower:
            return "Cash"
        return "UPI"

    def _extract_merchant(self, text: str) -> str:
        for pattern in self._MERCHANT_PATTERNS:
            match = pattern.search(text)
            if match:
                candidate = match.group(1).strip(" .:-*")
                # Filter false positives like "Rs" or "a/c" or pure digits
                if candidate and not candidate.isdigit() and len(candidate) >= 2:
                    if not re.match(r"^(?:rs|inr|a/c|acct|upi|your|bank)\b", candidate, re.I):
                        return " ".join(candidate.split())
        return ""

    def _parse_with_gemini(
        self,
        text: str,
        fallback_date: str | None = None,
    ) -> ParsedSMS | None:
        """Use google-genai (`gemini-2.5-flash`) or HTTPS REST fallback to parse SMS."""
        default_date = fallback_date or today_iso()
        prompt = (
            "Extract transaction details from this Indian bank/UPI SMS as strict JSON with keys: "
            '{"amount": number or null, "merchant": string, "tx_date": "YYYY-MM-DD", '
            '"account_last4": string, "payment_mode": "UPI|Credit Card|Debit Card|Cash|NetBanking", '
            '"category": "Food|Groceries|Fuel|Utilities|Shopping|Travel|Medical|Entertainment|Others"}. '
            f"If date is missing, use {default_date}. SMS: {sanitize_text(text, max_len=1000)}"
        )

        raw_json = ""
        try:
            from google import genai

            client = genai.Client(api_key=self.gemini_api_key)
            response = client.models.generate_content(
                model="gemini-2.5-flash",
                contents=prompt,
                config={"response_mime_type": "application/json"},
            )
            raw_json = (response.text or "").strip()
        except ImportError:
            raw_json = self._call_gemini_rest(prompt)
        except Exception:
            return None

        if not raw_json:
            return None

        try:
            data = json.loads(raw_json)
            if not isinstance(data, dict):
                return None
            amount_raw = data.get("amount")
            amount = validate_amount(amount_raw) if amount_raw is not None else None
            merchant = sanitize_text(data.get("merchant"), max_len=120)
            try:
                tx_date = validate_iso_date(str(data.get("tx_date") or default_date))
            except ValueError:
                tx_date = default_date
            account_last4 = re.sub(r"\D", "", str(data.get("account_last4") or ""))[-4:]
            payment_mode = sanitize_text(data.get("payment_mode"), max_len=30)
            if payment_mode not in PAYMENT_MODES:
                payment_mode = "UPI"
            category = sanitize_text(data.get("category"), max_len=60)
            if not category or (
                self.available_categories and category not in self.available_categories
            ):
                category = auto_categorize_merchant(
                    merchant, text, self.custom_rules, self.available_categories
                )
            return ParsedSMS(
                amount=amount,
                merchant=merchant,
                tx_date=tx_date,
                account_last4=account_last4,
                payment_mode=payment_mode,
                suggested_category=category,
                raw_text=text,
                confidence=0.95 if amount is not None else 0.5,
                parser_used="gemini",
            )
        except Exception:
            return None

    def _call_gemini_rest(self, prompt: str) -> str:
        """Secure HTTPS REST fallback for Android APK builds without google-genai."""
        try:
            import requests

            resp = requests.post(
                "https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent",
                headers={
                    "Content-Type": "application/json",
                    "x-goog-api-key": self.gemini_api_key,
                },
                json={
                    "contents": [{"parts": [{"text": prompt}]}],
                    "generationConfig": {"responseMimeType": "application/json"},
                },
                timeout=15,
            )
            resp.raise_for_status()
            payload = resp.json()
            return (
                payload.get("candidates", [{}])[0]
                .get("content", {})
                .get("parts", [{}])[0]
                .get("text", "")
                .strip()
            )
        except Exception:
            return ""


SMS_INITIAL_SYNC_DONE_KEY = "sms_initial_sync_done"


def resolve_sms_sync_months(db) -> int:
    """Return 2 calendar months for first-time sync, then 1 month thereafter."""
    return 1 if db.get_setting(SMS_INITIAL_SYNC_DONE_KEY, "") == "1" else 2


def sync_android_sms_for_months(
    db,
    months_back: int | None = None,
    limit: int = 300,
    added_txs: list | None = None,
) -> tuple[int, int, int]:
    """Fetch and import non-duplicate bank/UPI SMS from Android inbox.

    Uses 2 calendar months on first sync and 1 month thereafter unless `months_back`
    is explicitly provided. Returns (scanned_count, added_count, skipped_duplicates).
    """
    from core.models import Transaction

    provider = get_sms_provider(prefer_android_inbox=True)
    if not isinstance(provider, AndroidSMSProvider):
        raise RuntimeError(
            "Direct SMS inbox sync is only available on Android devices."
        )

    effective_months = months_back if months_back is not None else resolve_sms_sync_months(db)
    items = provider.fetch_sms_items(limit=limit, months_back=effective_months)
    if not items:
        db.set_setting(SMS_INITIAL_SYNC_DONE_KEY, "1")
        return 0, 0, 0

    api_key = db.get_setting("gemini_api_key", "")
    categories = [c.name for c in db.list_categories()]
    rules = db.list_merchant_rules()
    parser = SMSParser(
        gemini_api_key=api_key,
        custom_rules=rules,
        available_categories=categories,
    )
    parsed_list = parser.parse_items(items, use_gemini=bool(api_key))

    added = 0
    skipped = 0
    for parsed in parsed_list:
        if parsed.amount is None:
            continue
        dups = db.find_duplicate_transactions(
            parsed.amount,
            parsed.tx_date,
            parsed.merchant,
            raw_source_text=parsed.raw_text,
        )
        if dups:
            skipped += 1
            continue
        mode = parsed.payment_mode if parsed.payment_mode in PAYMENT_MODES else "UPI"
        tx = Transaction(
            amount=parsed.amount,
            category=parsed.suggested_category,
            payment_mode=mode,
            tx_date=parsed.tx_date,
            merchant=parsed.merchant,
            notes=f"Auto-synced from Android SMS ({parsed.parser_used})",
            source="sms",
            account_last4=parsed.account_last4,
            tags=["sms-sync"],
            raw_source_text=parsed.raw_text,
        )
        db.add_transaction(tx)
        if added_txs is not None:
            added_txs.append(tx)
        added += 1

    db.set_setting(SMS_INITIAL_SYNC_DONE_KEY, "1")
    return len(items), added, skipped
