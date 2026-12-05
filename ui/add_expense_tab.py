"""Tab 2: Add Expense screen with Manual Entry, SMS Parser, and Bill/Receipt OCR modes."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from kivy.metrics import dp
from kivymd.uix.boxlayout import MDBoxLayout
from kivymd.uix.button import MDFlatButton, MDRaisedButton
from kivymd.uix.card import MDCard
from kivymd.uix.gridlayout import MDGridLayout
from kivymd.uix.label import MDLabel
from kivymd.uix.menu import MDDropdownMenu
from kivymd.uix.scrollview import MDScrollView
from kivymd.uix.selectioncontrol import MDCheckbox
from kivymd.uix.textfield import MDTextField

from core.database import DatabaseRepository
from core.models import PAYMENT_MODES, LineItem, Transaction, today_iso
from core.platform_bridge import launch_android_camera
from core.security import is_sensitive_otp_sms, validate_amount, validate_iso_date
from services.analytics import AnalyticsService, format_inr
from services.bill_ocr import SUPPORTED_BILL_EXTENSIONS, BillOCRService
from services.categorizer import auto_categorize_merchant
from services.seeder import get_sample_indian_sms
from services.sms_parser import DesktopSMSProvider, SMSParser, resolve_sms_sync_months
from ui.widgets import (
    COLOR_CARD_BG,
    COLOR_PRIMARY,
    AlertBanner,
    show_confirm_dialog,
    show_file_chooser_dialog,
    show_info_dialog,
    show_sms_sync_result_dialog,
    trigger_android_sms_sync,
)


class AddExpenseTab(MDBoxLayout):
    """3-mode expense capture: Manual Entry, SMS Paste/Auto-Read, and Bill/Receipt OCR."""

    def __init__(
        self,
        db: DatabaseRepository,
        analytics: AnalyticsService,
        on_expense_saved=None,
        **kwargs,
    ) -> None:
        super().__init__(orientation="vertical", padding=dp(12), spacing=dp(8), **kwargs)
        self.db = db
        self.analytics = analytics
        self.on_expense_saved = on_expense_saved

        self._active_mode = "manual"  # manual | sms | bill
        self._current_source = "manual"
        self._parsed_tax: float = 0.0
        self._parsed_line_items: list[LineItem] = []
        self._parsed_raw_text: str = ""
        self._sample_sms_idx = 0
        self._cat_menu: MDDropdownMenu | None = None
        self._mode_menu: MDDropdownMenu | None = None

        # Mode Switcher Header
        mode_row = MDGridLayout(cols=3, spacing=dp(8), size_hint_y=None, height=dp(44))
        self.btn_manual = MDRaisedButton(text="Manual Entry", on_release=lambda *_: self.set_mode("manual"))
        self.btn_sms = MDFlatButton(text="SMS Parse", on_release=lambda *_: self.set_mode("sms"))
        self.btn_bill = MDFlatButton(text="Bill / Receipt", on_release=lambda *_: self.set_mode("bill"))
        mode_row.add_widget(self.btn_manual)
        mode_row.add_widget(self.btn_sms)
        mode_row.add_widget(self.btn_bill)
        self.add_widget(mode_row)

        self.scroll = MDScrollView()
        self.container = MDBoxLayout(
            orientation="vertical",
            spacing=dp(10),
            padding=(0, 0, 0, dp(20)),
            size_hint_y=None,
            adaptive_height=True,
        )
        self.scroll.add_widget(self.container)
        self.add_widget(self.scroll)

        # Dynamic input section (SMS or Bill) + Shared Confirmation Form
        self.mode_panel = MDBoxLayout(
            orientation="vertical",
            spacing=dp(8),
            size_hint_y=None,
            adaptive_height=True,
        )
        self.container.add_widget(self.mode_panel)

        self.alert_box = MDBoxLayout(
            orientation="vertical",
            spacing=dp(6),
            size_hint_y=None,
            adaptive_height=True,
        )
        self.container.add_widget(self.alert_box)

        self._build_confirmation_form()
        self.set_mode("manual")

    # ------------------------------------------------------------------
    # Mode Panels
    # ------------------------------------------------------------------
    def set_mode(self, mode: str) -> None:
        self._active_mode = mode
        for btn, target in (
            (self.btn_manual, "manual"),
            (self.btn_sms, "sms"),
            (self.btn_bill, "bill"),
        ):
            is_sel = target == mode
            btn.md_bg_color = COLOR_PRIMARY if is_sel else (0.90, 0.92, 0.95, 1)
            btn.text_color = (1, 1, 1, 1) if is_sel else (0.15, 0.15, 0.18, 1)

        self.mode_panel.clear_widgets()
        if mode == "manual":
            self._current_source = "manual"
        elif mode == "sms":
            self._build_sms_panel()
        elif mode == "bill":
            self._build_bill_panel()

    def _build_sms_panel(self) -> None:
        card = MDCard(
            orientation="vertical",
            padding=dp(12),
            spacing=dp(8),
            radius=[dp(10)],
            md_bg_color=COLOR_CARD_BG,
            elevation=1,
            size_hint_y=None,
            adaptive_height=True,
        )
        card.add_widget(
            MDLabel(
                text="Paste Bank / UPI SMS Alert(s)",
                font_style="Subtitle1",
                bold=True,
                adaptive_height=True,
            )
        )
        self.sms_input = MDTextField(
            hint_text="Paste ICICI, HDFC, SBI, GPay, PhonePe SMS here (separate multiple with blank line)",
            mode="rectangle",
            multiline=True,
            size_hint_y=None,
            height=dp(110),
        )
        card.add_widget(self.sms_input)

        btn_grid = MDGridLayout(cols=2, spacing=dp(8), size_hint_y=None, height=dp(92))
        btn_grid.add_widget(MDRaisedButton(text="Parse & Pre-fill", on_release=lambda *_: self._parse_sms_text()))
        btn_grid.add_widget(MDFlatButton(text="Load Sample SMS", on_release=lambda *_: self._load_sample_sms()))
        btn_grid.add_widget(MDFlatButton(text="Import CSV / TXT", on_release=lambda *_: self._choose_sms_file()))
        self.android_sync_btn = MDFlatButton(
            text=self._android_sync_label(),
            on_release=lambda *_: self._read_android_sms(),
        )
        btn_grid.add_widget(self.android_sync_btn)
        card.add_widget(btn_grid)

        self.sms_status_label = MDLabel(
            text="Offline regex parser active"
            + (" + Gemini 2.5 Flash fallback enabled." if self.db.get_setting("gemini_api_key") else " (add Gemini key in Settings for AI fallback)."),
            font_style="Caption",
            theme_text_color="Secondary",
            adaptive_height=True,
        )
        card.add_widget(self.sms_status_label)
        self.mode_panel.add_widget(card)

    def _build_bill_panel(self) -> None:
        card = MDCard(
            orientation="vertical",
            padding=dp(12),
            spacing=dp(8),
            radius=[dp(10)],
            md_bg_color=COLOR_CARD_BG,
            elevation=1,
            size_hint_y=None,
            adaptive_height=True,
        )
        card.add_widget(
            MDLabel(
                text="Bill / Receipt Image or PDF Upload",
                font_style="Subtitle1",
                bold=True,
                adaptive_height=True,
            )
        )
        btn_row = MDGridLayout(cols=2, spacing=dp(8), size_hint_y=None, height=dp(44))
        btn_row.add_widget(
            MDRaisedButton(
                text="Choose Receipt File",
                on_release=lambda *_: self._choose_bill_file(),
            )
        )
        btn_row.add_widget(
            MDFlatButton(
                text="Camera Capture (Android)",
                on_release=lambda *_: self._trigger_camera_capture(),
            )
        )
        card.add_widget(btn_row)

        self.bill_summary_label = MDLabel(
            text="Supported formats: .jpg, .jpeg, .png, .pdf. Parsed fields pre-fill the confirmation form below.",
            font_style="Caption",
            theme_text_color="Secondary",
            adaptive_height=True,
        )
        card.add_widget(self.bill_summary_label)
        self.mode_panel.add_widget(card)

    # ------------------------------------------------------------------
    # Shared Confirmation Form
    # ------------------------------------------------------------------
    def _build_confirmation_form(self) -> None:
        card = MDCard(
            orientation="vertical",
            padding=dp(12),
            spacing=dp(10),
            radius=[dp(10)],
            md_bg_color=COLOR_CARD_BG,
            elevation=1,
            size_hint_y=None,
            adaptive_height=True,
        )
        card.add_widget(
            MDLabel(
                text="Expense Details & Confirmation",
                font_style="Subtitle1",
                bold=True,
                adaptive_height=True,
            )
        )

        self.amount_field = MDTextField(
            hint_text="Amount (INR ₹)",
            input_filter="float",
            mode="rectangle",
        )
        self.merchant_field = MDTextField(
            hint_text="Merchant / Payee (auto-categorizes known brands)",
            mode="rectangle",
        )
        self.merchant_field.bind(text=self._on_merchant_text_change)

        # Category & Payment Mode Dropdown Buttons
        select_row = MDGridLayout(cols=2, spacing=dp(8), size_hint_y=None, height=dp(48))
        self.selected_category = "Food"
        self.cat_btn = MDFlatButton(
            text=f"Category: {self.selected_category}",
            on_release=lambda *_: self._open_category_menu(),
        )
        self.selected_payment_mode = "UPI"
        self.mode_btn = MDFlatButton(
            text=f"Mode: {self.selected_payment_mode}",
            on_release=lambda *_: self._open_payment_mode_menu(),
        )
        select_row.add_widget(self.cat_btn)
        select_row.add_widget(self.mode_btn)

        # Date Field + Date Picker
        date_row = MDBoxLayout(orientation="horizontal", spacing=dp(8), size_hint_y=None, height=dp(58))
        self.date_field = MDTextField(
            hint_text="Date (YYYY-MM-DD)",
            text=today_iso(),
            mode="rectangle",
        )
        date_row.add_widget(self.date_field)
        date_row.add_widget(
            MDFlatButton(
                text="Pick Date",
                size_hint_x=None,
                width=dp(100),
                on_release=lambda *_: self._open_date_picker(),
            )
        )

        self.account_field = MDTextField(
            hint_text="Account / Card Last 4 Digits (optional)",
            max_text_length=4,
            mode="rectangle",
        )
        self.tags_field = MDTextField(
            hint_text="Tags (comma-separated, e.g. dining, work)",
            mode="rectangle",
        )
        self.notes_field = MDTextField(
            hint_text="Notes / Line Items Summary",
            mode="rectangle",
            multiline=True,
            size_hint_y=None,
            height=dp(72),
        )

        rec_row = MDBoxLayout(orientation="horizontal", spacing=dp(8), size_hint_y=None, height=dp(40))
        self.recurring_checkbox = MDCheckbox(size_hint=(None, None), size=(dp(36), dp(36)))
        rec_row.add_widget(self.recurring_checkbox)
        rec_row.add_widget(MDLabel(text="Recurring Monthly Expense", font_style="Body2"))

        action_row = MDGridLayout(cols=2, spacing=dp(8), size_hint_y=None, height=dp(46))
        action_row.add_widget(
            MDRaisedButton(
                text="Save Expense",
                on_release=lambda *_: self._attempt_save(),
            )
        )
        action_row.add_widget(
            MDFlatButton(
                text="Clear Form",
                on_release=lambda *_: self.clear_form(),
            )
        )

        self.status_label = MDLabel(
            text="",
            font_style="Caption",
            theme_text_color="Custom",
            text_color=(0.12, 0.50, 0.25, 1),
            adaptive_height=True,
        )

        for widget in (
            self.amount_field,
            self.merchant_field,
            select_row,
            date_row,
            self.account_field,
            self.tags_field,
            self.notes_field,
            rec_row,
            action_row,
            self.status_label,
        ):
            card.add_widget(widget)

        self.container.add_widget(card)

    # ------------------------------------------------------------------
    # Dropdowns, Pickers & Smart Auto-Categorization
    # ------------------------------------------------------------------
    def _on_merchant_text_change(self, _instance, value: str) -> None:
        if not value.strip():
            return
        categories = [c.name for c in self.db.list_categories()]
        rules = self.db.list_merchant_rules()
        suggested = auto_categorize_merchant(
            merchant=value,
            custom_rules=rules,
            available_categories=categories,
        )
        if suggested != "Others":
            self.selected_category = suggested
            self.cat_btn.text = f"Category: {suggested}"

    def _open_category_menu(self) -> None:
        categories = [c.name for c in self.db.list_categories()]
        items = [
            {
                "text": cat,
                "viewclass": "OneLineListItem",
                "on_release": lambda x=cat: self._select_category(x),
            }
            for cat in categories
        ]
        self._cat_menu = MDDropdownMenu(caller=self.cat_btn, items=items, width_mult=4)
        self._cat_menu.open()

    def _select_category(self, cat: str) -> None:
        self.selected_category = cat
        self.cat_btn.text = f"Category: {cat}"
        if self._cat_menu:
            self._cat_menu.dismiss()

    def _open_payment_mode_menu(self) -> None:
        items = [
            {
                "text": mode,
                "viewclass": "OneLineListItem",
                "on_release": lambda x=mode: self._select_payment_mode(x),
            }
            for mode in PAYMENT_MODES
        ]
        self._mode_menu = MDDropdownMenu(caller=self.mode_btn, items=items, width_mult=4)
        self._mode_menu.open()

    def _select_payment_mode(self, mode: str) -> None:
        self.selected_payment_mode = mode
        self.mode_btn.text = f"Mode: {mode}"
        if self._mode_menu:
            self._mode_menu.dismiss()

    def _open_date_picker(self) -> None:
        try:
            from kivymd.uix.pickers import MDDatePicker

            picker = MDDatePicker()
            picker.bind(on_save=lambda _inst, val, _rng: self._set_date(val.isoformat()))
            picker.open()
        except Exception:
            show_info_dialog("Date Entry", "Enter date directly in YYYY-MM-DD format.")

    def _set_date(self, date_str: str) -> None:
        self.date_field.text = date_str

    # ------------------------------------------------------------------
    # SMS Actions
    # ------------------------------------------------------------------
    def _make_sms_parser(self) -> SMSParser:
        api_key = self.db.get_setting("gemini_api_key", "")
        categories = [c.name for c in self.db.list_categories()]
        rules = self.db.list_merchant_rules()
        return SMSParser(
            gemini_api_key=api_key,
            custom_rules=rules,
            available_categories=categories,
        )

    def _load_sample_sms(self) -> None:
        samples = get_sample_indian_sms()
        self.sms_input.text = samples[self._sample_sms_idx % len(samples)]
        self._sample_sms_idx += 1

    def _parse_sms_text(self) -> None:
        raw = self.sms_input.text.strip()
        if not raw:
            show_info_dialog("Empty SMS", "Please paste at least one bank or UPI SMS alert.")
            return
        if is_sensitive_otp_sms(raw):
            show_info_dialog(
                "Sensitive OTP Blocked",
                "OTP, PIN, and CVV messages are blocked from storage and AI parsing for your security.",
            )
            return
        try:
            provider = DesktopSMSProvider(pasted_text=raw)
            messages = provider.fetch_messages()
            self._process_sms_messages(messages)
        except Exception as exc:
            show_info_dialog("SMS Parse Error", str(exc))

    def _choose_sms_file(self) -> None:
        show_file_chooser_dialog(
            title="Select SMS CSV or TXT Export",
            filters=["*.csv", "*.txt"],
            on_select=self._import_sms_file,
        )

    def _import_sms_file(self, path: Path) -> None:
        try:
            provider = DesktopSMSProvider(file_path=path)
            messages = provider.fetch_messages(limit=100)
        except Exception as exc:
            show_info_dialog("SMS Import Error", str(exc))
            return
        if not messages:
            show_info_dialog("No Messages", f"No valid transaction SMS rows found in {path.name}.")
            return
        self._process_sms_messages(messages)

    def _android_sync_label(self) -> str:
        months = resolve_sms_sync_months(self.db)
        return "Sync 2M SMS (Android)" if months >= 2 else "Sync 1M SMS (Android)"

    def refresh_sync_label(self) -> None:
        if hasattr(self, "android_sync_btn"):
            self.android_sync_btn.text = self._android_sync_label()

    def _on_android_synced(self, msg: str) -> None:
        self.refresh_sync_label()
        self._refresh_alerts_and_notify(msg)

    def _read_android_sms(self) -> None:
        trigger_android_sms_sync(
            self.db,
            on_synced=self._on_android_synced,
            on_data_changed=self.on_expense_saved,
        )

    def _process_sms_messages(self, messages: list[str]) -> None:
        parser = self._make_sms_parser()
        parsed_list = parser.parse_batch(messages, use_gemini=bool(parser.gemini_api_key))
        valid = [p for p in parsed_list if p.amount is not None]
        if not valid:
            show_info_dialog("Could Not Parse", "No valid transaction amount detected in the SMS text.")
            return

        if len(valid) == 1:
            p = valid[0]
            self._current_source = "sms"
            self._parsed_raw_text = p.raw_text
            self.amount_field.text = f"{p.amount:.2f}"
            self.merchant_field.text = p.merchant
            self.date_field.text = p.tx_date
            self.account_field.text = p.account_last4
            self._select_payment_mode(p.payment_mode if p.payment_mode in PAYMENT_MODES else "UPI")
            self._select_category(p.suggested_category)
            self.notes_field.text = f"Parsed via {p.parser_used.upper()} SMS"
            self.sms_status_label.text = (
                f"Extracted {format_inr(p.amount)} at '{p.merchant or 'Unknown'}' "
                f"(confidence {int(p.confidence * 100)}%, {p.parser_used}). Review & save below."
            )
        else:
            def _import_all() -> None:
                added_txs: list[Transaction] = []
                skipped = 0
                for item in valid:
                    if item.amount is None:
                        continue
                    dups = self.db.find_duplicate_transactions(
                        item.amount,
                        item.tx_date,
                        item.merchant,
                        raw_source_text=item.raw_text,
                    )
                    if dups:
                        skipped += 1
                        continue
                    tx = Transaction(
                        amount=item.amount,
                        category=item.suggested_category,
                        payment_mode=item.payment_mode if item.payment_mode in PAYMENT_MODES else "UPI",
                        tx_date=item.tx_date,
                        merchant=item.merchant,
                        notes=f"Batch SMS import ({item.parser_used})",
                        source="sms",
                        account_last4=item.account_last4,
                        raw_source_text=item.raw_text,
                    )
                    self.db.add_transaction(tx)
                    added_txs.append(tx)
                summary = f"Batch SMS complete: {len(added_txs)} added, {skipped} duplicate(s) skipped."
                self._refresh_alerts_and_notify(summary)
                if added_txs:
                    show_sms_sync_result_dialog(
                        self.db,
                        title="Batch SMS Import Complete",
                        summary_text=summary,
                        added_txs=added_txs,
                        on_data_changed=self.on_expense_saved,
                    )

            show_confirm_dialog(
                "Batch SMS Import",
                f"Detected {len(valid)} transactions from {len(messages)} SMS messages. "
                "Import all non-duplicate entries directly?",
                on_confirm=_import_all,
                confirm_text="Import All",
            )

    # ------------------------------------------------------------------
    # Bill / Receipt OCR Actions
    # ------------------------------------------------------------------
    def _choose_bill_file(self) -> None:
        filters = [f"*{ext}" for ext in SUPPORTED_BILL_EXTENSIONS]
        show_file_chooser_dialog(
            title="Select Receipt Image or PDF",
            filters=filters,
            on_select=self._parse_bill_file,
        )

    def _trigger_camera_capture(self) -> None:
        ok, msg = launch_android_camera(
            output_path=None,
            on_result=lambda path: self._parse_bill_file(Path(path)) if path else None,
        )
        if not ok:
            show_info_dialog("Camera Hook", msg)

    def _parse_bill_file(self, path: Path) -> None:
        api_key = self.db.get_setting("gemini_api_key", "")
        categories = [c.name for c in self.db.list_categories()]
        rules = self.db.list_merchant_rules()
        ocr = BillOCRService(
            gemini_api_key=api_key,
            custom_rules=rules,
            available_categories=categories,
        )
        try:
            parsed = ocr.parse_file(path, use_gemini=bool(api_key))
        except Exception as exc:
            show_info_dialog("Bill Parsing Error", str(exc))
            return

        self._current_source = "bill"
        self._parsed_tax = parsed.tax_amount
        self._parsed_line_items = parsed.line_items
        self._parsed_raw_text = parsed.raw_text

        if parsed.grand_total is not None:
            self.amount_field.text = f"{parsed.grand_total:.2f}"
        self.merchant_field.text = parsed.merchant
        self.date_field.text = parsed.tx_date
        self._select_category(parsed.suggested_category)

        item_lines = [
            f"- {it.description}: {format_inr(it.total_price)}"
            for it in parsed.line_items[:8]
        ]
        summary_parts = [f"File: {path.name} ({parsed.parser_used})"]
        if parsed.tax_amount > 0:
            summary_parts.append(f"Tax: {format_inr(parsed.tax_amount)}")
        if parsed.line_items:
            summary_parts.append(f"Items ({len(parsed.line_items)}): " + "; ".join(item_lines))
        else:
            summary_parts.append("No line items detected automatically; verify Grand Total & Merchant below.")

        self.bill_summary_label.text = "\n".join(summary_parts)
        self.notes_field.text = " | ".join(summary_parts[:3])
        self.status_label.text = "Receipt fields pre-filled. Verify and click Save Expense."

    # ------------------------------------------------------------------
    # Save, Duplicate Detection & Budget Alerts
    # ------------------------------------------------------------------
    def _attempt_save(self) -> None:
        raw_amount = (self.amount_field.text or "").strip()
        try:
            amount = validate_amount(raw_amount)
        except ValueError as exc:
            show_info_dialog("Invalid Amount", str(exc))
            return

        tx_date = (self.date_field.text or "").strip() or today_iso()
        try:
            tx_date = validate_iso_date(tx_date)
        except ValueError:
            show_info_dialog("Invalid Date", "Please enter date in YYYY-MM-DD format.")
            return

        merchant = (self.merchant_field.text or "").strip()
        tags = [t.strip() for t in (self.tags_field.text or "").split(",") if t.strip()]

        tx = Transaction(
            amount=amount,
            category=self.selected_category,
            payment_mode=self.selected_payment_mode,
            tx_date=tx_date,
            merchant=merchant,
            notes=(self.notes_field.text or "").strip(),
            is_recurring=bool(self.recurring_checkbox.active),
            source=self._current_source,
            account_last4=(self.account_field.text or "").strip(),
            tags=tags,
            tax_amount=self._parsed_tax,
            line_items=list(self._parsed_line_items),
            raw_source_text=self._parsed_raw_text,
        )

        duplicates = self.db.find_duplicate_transactions(tx.amount, tx.tx_date, tx.merchant)
        if duplicates:
            dup = duplicates[0]
            show_confirm_dialog(
                "Possible Duplicate Transaction",
                f"A matching expense already exists:\n"
                f"• {dup.tx_date} | {dup.merchant or 'Unknown'} | {format_inr(dup.amount)} ({dup.category})\n\n"
                "Do you still want to save this transaction?",
                on_confirm=lambda: self._commit_save(tx),
                confirm_text="Save Anyway",
            )
            return

        self._commit_save(tx)

    def _commit_save(self, tx: Transaction) -> None:
        self.db.add_transaction(tx)
        self.clear_form(keep_status=True)
        self._refresh_alerts_and_notify(
            f"Saved {format_inr(tx.amount)} under {tx.category} ({tx.tx_date})."
        )

    def _refresh_alerts_and_notify(self, status_msg: str) -> None:
        self.status_label.text = status_msg
        self.alert_box.clear_widgets()
        alerts = self.analytics.get_active_alerts()
        for alert in alerts:
            self.alert_box.add_widget(AlertBanner(alert["level"], alert["message"]))
        if self.on_expense_saved:
            self.on_expense_saved()

    def clear_form(self, keep_status: bool = False) -> None:
        self.amount_field.text = ""
        self.merchant_field.text = ""
        self.date_field.text = today_iso()
        self.account_field.text = ""
        self.tags_field.text = ""
        self.notes_field.text = ""
        self.recurring_checkbox.active = False
        self._parsed_tax = 0.0
        self._parsed_line_items = []
        self._parsed_raw_text = ""
        self._current_source = "manual" if self._active_mode == "manual" else self._active_mode
        if not keep_status:
            self.status_label.text = ""
