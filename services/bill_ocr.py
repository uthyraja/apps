"""Receipt & Bill OCR service using Gemini Vision (gemini-2.5-flash) with offline fallbacks."""

from __future__ import annotations

import base64
import json
import mimetypes
import re
from datetime import datetime
from pathlib import Path
from typing import Mapping

from core.models import LineItem, ParsedBill, today_iso
from core.security import (
    MAX_BILL_FILE_BYTES,
    sanitize_text,
    validate_amount,
    validate_iso_date,
    validate_upload_file,
)
from services.categorizer import auto_categorize_merchant


SUPPORTED_BILL_EXTENSIONS: tuple[str, ...] = (
    ".jpg",
    ".jpeg",
    ".png",
    ".webp",
    ".bmp",
    ".pdf",
)


class BillOCRService:
    """Extracts structured expense fields from receipt images and PDFs."""

    _DATE_PATTERNS: tuple[tuple[re.Pattern[str], tuple[str, ...]], ...] = (
        (re.compile(r"\b(\d{4}-\d{2}-\d{2})\b"), ("%Y-%m-%d",)),
        (
            re.compile(r"\b(\d{1,2}[-/][A-Za-z]{3}[-/]\d{2,4})\b"),
            ("%d-%b-%y", "%d-%b-%Y", "%d/%b/%y", "%d/%b/%Y"),
        ),
        (
            re.compile(r"\b(\d{1,2}[-/]\d{1,2}[-/]\d{2,4})\b"),
            ("%d-%m-%y", "%d-%m-%Y", "%d/%m/%y", "%d/%m/%Y"),
        ),
    )

    _TOTAL_PATTERNS: tuple[re.Pattern[str], ...] = (
        re.compile(
            r"(?:grand\s*total|net\s*payable|total\s*payable|amount\s*due|invoice\s*total|bill\s*total)\s*[:\-]?\s*(?:rs\.?|inr|₹)?\s*([0-9][0-9,]*(?:\.[0-9]{1,2})?)",
            re.IGNORECASE,
        ),
        re.compile(
            r"(?:^|\s)total\s*[:\-]?\s*(?:rs\.?|inr|₹)?\s*([0-9][0-9,]*(?:\.[0-9]{1,2})?)",
            re.IGNORECASE,
        ),
    )

    _TAX_PATTERN = re.compile(
        r"(?:total\s*tax|gst|cgst|sgst|igst|vat|tax)\s*(?:@\s*\d+(?:\.\d+)?%?)?\s*[:\-]?\s*(?:rs\.?|inr|₹)?\s*([0-9][0-9,]*(?:\.[0-9]{1,2})?)",
        re.IGNORECASE,
    )

    _LINE_ITEM_PATTERN = re.compile(
        r"^([A-Za-z0-9][A-Za-z0-9 &().,/_-]{1,45}?)\s+(?:(\d+(?:\.\d+)?)\s*[xX*]\s*(\d+(?:\.\d{1,2})?)\s+)?(?:rs\.?|inr|₹)?\s*(\d+(?:,\d{3})*(?:\.\d{1,2})?)$"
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

    def parse_file(self, file_path: str | Path, use_gemini: bool = True) -> ParsedBill:
        """Extract bill details from an image or PDF file."""
        path = validate_upload_file(Path(file_path), max_bytes=MAX_BILL_FILE_BYTES)

        suffix = path.suffix.lower()
        if suffix not in SUPPORTED_BILL_EXTENSIONS:
            raise ValueError(
                f"Unsupported bill file format '{suffix}'. Supported: {SUPPORTED_BILL_EXTENSIONS}"
            )

        if use_gemini and self.gemini_api_key:
            gemini_result = self._parse_with_gemini_vision(path)
            if gemini_result is not None:
                return gemini_result

        if suffix == ".pdf":
            raw_text = self._extract_pdf_text(path)
            parsed = self.parse_receipt_text(raw_text, parser_used="pypdf")
            return parsed

        raw_text = self._extract_image_text_tesseract(path)
        return self.parse_receipt_text(raw_text, parser_used="tesseract")

    def parse_receipt_text(self, raw_text: str, parser_used: str = "regex") -> ParsedBill:
        """Parse extracted receipt text into merchant, date, tax, line items, and grand total."""
        lines = [line.strip() for line in (raw_text or "").splitlines() if line.strip()]
        if not lines:
            return ParsedBill(tx_date=today_iso(), raw_text=raw_text or "", parser_used=parser_used)

        merchant = self._extract_merchant(lines)
        tx_date = self._extract_date(raw_text)
        tax_amount = self._extract_tax(lines)
        grand_total = self._extract_grand_total(lines)
        line_items = self._extract_line_items(lines)

        if grand_total is None and line_items:
            grand_total = round(sum(item.total_price for item in line_items) + tax_amount, 2)

        category = auto_categorize_merchant(
            merchant=merchant,
            raw_text=raw_text,
            custom_rules=self.custom_rules,
            available_categories=self.available_categories,
        )

        return ParsedBill(
            merchant=merchant,
            tx_date=tx_date,
            tax_amount=tax_amount,
            grand_total=grand_total,
            line_items=line_items,
            suggested_category=category,
            raw_text=raw_text,
            parser_used=parser_used,
        )

    def _extract_merchant(self, lines: list[str]) -> str:
        skip_words = ("tax invoice", "receipt", "bill", "gstin", "invoice", "cash memo")
        for line in lines[:5]:
            lower = line.lower()
            if any(lower == sw or lower.startswith(sw + ":") for sw in skip_words):
                continue
            if re.search(r"[A-Za-z]{2,}", line) and not re.match(r"^\d[\d\s:/-]+$", line):
                return line[:60]
        return lines[0][:60] if lines else ""

    def _extract_date(self, text: str) -> str:
        for pattern, formats in self._DATE_PATTERNS:
            match = pattern.search(text)
            if not match:
                continue
            token = match.group(1).strip()
            for fmt in formats:
                try:
                    return datetime.strptime(token, fmt).date().isoformat()
                except ValueError:
                    continue
        return today_iso()

    def _extract_tax(self, lines: list[str]) -> float:
        taxes: list[float] = []
        has_combined_tax = False
        for line in lines:
            lower = line.lower()
            match = self._TAX_PATTERN.search(line)
            if match:
                val = float(match.group(1).replace(",", ""))
                if "total tax" in lower:
                    has_combined_tax = True
                    return round(val, 2)
                taxes.append(val)
        if not has_combined_tax and taxes:
            return round(sum(taxes), 2)
        return 0.0

    def _extract_grand_total(self, lines: list[str]) -> float | None:
        # Search bottom-up so Grand Total wins over subtotals
        for pattern in self._TOTAL_PATTERNS:
            for line in reversed(lines):
                if "subtotal" in line.lower() or "sub total" in line.lower():
                    continue
                match = pattern.search(line)
                if match:
                    try:
                        return round(float(match.group(1).replace(",", "")), 2)
                    except ValueError:
                        continue
        return None

    def _extract_line_items(self, lines: list[str]) -> list[LineItem]:
        ignore_prefixes = (
            "subtotal",
            "sub total",
            "grand total",
            "total",
            "tax",
            "gst",
            "cgst",
            "sgst",
            "igst",
            "discount",
            "round off",
            "net payable",
            "cash",
            "upi",
            "card",
            "change",
        )
        items: list[LineItem] = []
        for line in lines:
            lower = line.lower()
            if any(lower.startswith(prefix) for prefix in ignore_prefixes):
                continue
            match = self._LINE_ITEM_PATTERN.match(line)
            if not match:
                continue
            desc = match.group(1).strip(" .:-")
            qty = float(match.group(2)) if match.group(2) else 1.0
            total_val = float(match.group(4).replace(",", ""))
            unit_val = float(match.group(3)) if match.group(3) else round(total_val / max(qty, 1.0), 2)
            if desc and total_val > 0:
                items.append(
                    LineItem(
                        description=desc,
                        quantity=qty,
                        unit_price=unit_val,
                        total_price=round(total_val, 2),
                    )
                )
        return items

    def _extract_pdf_text(self, path: Path) -> str:
        try:
            from pypdf import PdfReader
        except ImportError:
            return ""
        try:
            reader = PdfReader(str(path))
            return "\n".join((page.extract_text() or "") for page in reader.pages[:20])
        except Exception:
            return ""

    def _extract_image_text_tesseract(self, path: Path) -> str:
        try:
            import pytesseract  # type: ignore
            from PIL import Image
        except ImportError:
            return ""
        try:
            with Image.open(path) as img:
                return pytesseract.image_to_string(img)
        except Exception:
            return ""

    def _parse_with_gemini_vision(self, path: Path) -> ParsedBill | None:
        """Use google-genai (`gemini-2.5-flash`) or HTTPS REST fallback for receipt/PDF OCR."""
        mime_type, _ = mimetypes.guess_type(str(path))
        if not mime_type:
            mime_type = "application/pdf" if path.suffix.lower() == ".pdf" else "image/jpeg"

        prompt = (
            "Extract receipt/bill data as strict JSON with keys: "
            '{"merchant": string, "tx_date": "YYYY-MM-DD", "tax_amount": number, '
            '"grand_total": number, "category": "Food|Groceries|Fuel|Utilities|Shopping|Travel|Medical|Entertainment|Others", '
            '"line_items": [{"description": string, "quantity": number, "unit_price": number, "total_price": number}]}. '
            f"If date is missing, use {today_iso()}."
        )

        file_bytes = path.read_bytes()
        raw_json = ""
        try:
            from google import genai
            from google.genai import types

            client = genai.Client(api_key=self.gemini_api_key)
            response = client.models.generate_content(
                model="gemini-2.5-flash",
                contents=[
                    types.Part.from_bytes(data=file_bytes, mime_type=mime_type),
                    prompt,
                ],
                config={"response_mime_type": "application/json"},
            )
            raw_json = (response.text or "").strip()
        except ImportError:
            raw_json = self._call_gemini_vision_rest(file_bytes, mime_type, prompt)
        except Exception:
            return None

        if not raw_json:
            return None

        try:
            data = json.loads(raw_json)
            if not isinstance(data, dict):
                return None
            merchant = sanitize_text(data.get("merchant"), max_len=120)
            try:
                tx_date = validate_iso_date(str(data.get("tx_date") or today_iso()))
            except ValueError:
                tx_date = today_iso()
            tax_raw = float(data.get("tax_amount") or 0.0)
            tax_amount = round(max(0.0, tax_raw), 2) if tax_raw == tax_raw else 0.0
            gt_raw = data.get("grand_total")
            grand_total = validate_amount(gt_raw) if gt_raw is not None else None
            raw_items = data.get("line_items") or []
            items = [LineItem.from_dict(item) for item in raw_items[:100] if isinstance(item, dict)]
            category = sanitize_text(data.get("category"), max_len=60)
            if not category or (
                self.available_categories and category not in self.available_categories
            ):
                category = auto_categorize_merchant(
                    merchant, "", self.custom_rules, self.available_categories
                )
            return ParsedBill(
                merchant=merchant,
                tx_date=tx_date,
                tax_amount=tax_amount,
                grand_total=grand_total,
                line_items=items,
                suggested_category=category,
                raw_text=sanitize_text(raw_json, max_len=2000),
                parser_used="gemini_vision",
            )
        except Exception:
            return None

    def _call_gemini_vision_rest(self, file_bytes: bytes, mime_type: str, prompt: str) -> str:
        """Secure HTTPS REST fallback for Android APK builds without google-genai."""
        try:
            import requests

            b64_data = base64.b64encode(file_bytes).decode("ascii")
            resp = requests.post(
                "https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent",
                headers={
                    "Content-Type": "application/json",
                    "x-goog-api-key": self.gemini_api_key,
                },
                json={
                    "contents": [
                        {
                            "parts": [
                                {"inline_data": {"mime_type": mime_type, "data": b64_data}},
                                {"text": prompt},
                            ]
                        }
                    ],
                    "generationConfig": {"responseMimeType": "application/json"},
                },
                timeout=20,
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
