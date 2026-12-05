"""Tab 3: Reports & Analytics screen with filters, Matplotlib charts, and CSV/Excel/PDF export."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from kivy.clock import Clock
from kivy.metrics import dp
from kivy.uix.image import Image
from kivymd.uix.boxlayout import MDBoxLayout
from kivymd.uix.button import MDFlatButton, MDIconButton, MDRaisedButton
from kivymd.uix.card import MDCard
from kivymd.uix.gridlayout import MDGridLayout
from kivymd.uix.label import MDLabel
from kivymd.uix.menu import MDDropdownMenu
from kivymd.uix.scrollview import MDScrollView
from kivymd.uix.textfield import MDTextField

from core.database import DatabaseRepository
from core.models import PAYMENT_MODES, Transaction, TransactionFilter, current_month_iso
from core.platform_bridge import get_app_data_dir, get_exports_dir, save_to_downloads, share_file
from services.analytics import AnalyticsService, format_inr
from ui.widgets import (
    COLOR_CARD_BG,
    COLOR_PRIMARY,
    show_category_picker_dialog,
    show_confirm_dialog,
    show_file_chooser_dialog,
    show_info_dialog,
)


class ReportsTab(MDBoxLayout):
    """Filterable transaction history, Matplotlib charts, and CSV/Excel/PDF export."""

    PAGE_SIZE = 25

    def __init__(
        self,
        db: DatabaseRepository,
        analytics: AnalyticsService,
        on_data_changed=None,
        defer_load: bool = True,
        **kwargs,
    ) -> None:
        super().__init__(orientation="vertical", padding=dp(12), spacing=dp(8), **kwargs)
        self.db = db
        self.analytics = analytics
        self.on_data_changed = on_data_changed

        self._selected_category = "All"
        self._selected_mode = "All"
        self._chart_kind = "pie"  # pie | daily | monthly | budget
        self._cat_menu: MDDropdownMenu | None = None
        self._mode_menu: MDDropdownMenu | None = None
        self._filtered_txs: list[Transaction] = []
        self._visible_limit = self.PAGE_SIZE
        self._dirty = True
        self._last_chart_sig: tuple | None = None
        self._chart_event = None

        self._chart_path = get_app_data_dir() / "charts" / "active_report_chart.png"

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

        self._build_filters_card()
        self._build_charts_card()
        self._build_export_and_table_section()
        if not defer_load:
            self.refresh(render_chart=False)

    def _build_filters_card(self) -> None:
        card = MDCard(
            orientation="vertical",
            padding=dp(10),
            spacing=dp(8),
            radius=[dp(10)],
            md_bg_color=COLOR_CARD_BG,
            elevation=1,
            size_hint_y=None,
            adaptive_height=True,
        )
        card.add_widget(
            MDLabel(text="Filter Transactions", font_style="Subtitle1", bold=True, adaptive_height=True)
        )

        date_row = MDGridLayout(cols=2, spacing=dp(8), size_hint_y=None, height=dp(54))
        self.start_date_field = MDTextField(hint_text="Start Date (YYYY-MM-DD)", mode="rectangle")
        self.end_date_field = MDTextField(hint_text="End Date (YYYY-MM-DD)", mode="rectangle")
        date_row.add_widget(self.start_date_field)
        date_row.add_widget(self.end_date_field)
        card.add_widget(date_row)

        drop_row = MDGridLayout(cols=2, spacing=dp(8), size_hint_y=None, height=dp(44))
        self.cat_filter_btn = MDFlatButton(
            text="Category: All",
            on_release=lambda *_: self._open_category_filter(),
        )
        self.mode_filter_btn = MDFlatButton(
            text="Mode: All",
            on_release=lambda *_: self._open_mode_filter(),
        )
        drop_row.add_widget(self.cat_filter_btn)
        drop_row.add_widget(self.mode_filter_btn)
        card.add_widget(drop_row)

        self.search_field = MDTextField(
            hint_text="Search merchant, notes, or tag...",
            mode="rectangle",
        )
        card.add_widget(self.search_field)

        btn_row = MDGridLayout(cols=2, spacing=dp(8), size_hint_y=None, height=dp(42))
        btn_row.add_widget(MDRaisedButton(text="Apply Filters", on_release=lambda *_: self.refresh()))
        btn_row.add_widget(MDFlatButton(text="Reset Filters", on_release=lambda *_: self._reset_filters()))
        card.add_widget(btn_row)

        self.container.add_widget(card)

    def _build_charts_card(self) -> None:
        card = MDCard(
            orientation="vertical",
            padding=dp(10),
            spacing=dp(8),
            radius=[dp(10)],
            md_bg_color=COLOR_CARD_BG,
            elevation=1,
            size_hint_y=None,
            adaptive_height=True,
        )
        card.add_widget(
            MDLabel(text="Visual Analytics", font_style="Subtitle1", bold=True, adaptive_height=True)
        )

        chart_btns = MDGridLayout(cols=4, spacing=dp(4), size_hint_y=None, height=dp(40))
        self.chart_btn_map: dict[str, MDRaisedButton | MDFlatButton] = {}
        for kind, label in (
            ("pie", "Pie"),
            ("daily", "Daily Bar"),
            ("monthly", "Monthly"),
            ("budget", "Budget vs Act"),
        ):
            btn = MDFlatButton(text=label, on_release=lambda _x, k=kind: self._switch_chart(k))
            self.chart_btn_map[kind] = btn
            chart_btns.add_widget(btn)
        card.add_widget(chart_btns)

        self.chart_image = Image(
            size_hint_y=None,
            height=dp(260),
            fit_mode="contain",
            nocache=True,
        )
        card.add_widget(self.chart_image)
        self.container.add_widget(card)

    def _build_export_and_table_section(self) -> None:
        export_card = MDCard(
            orientation="vertical",
            padding=dp(10),
            spacing=dp(8),
            radius=[dp(10)],
            md_bg_color=COLOR_CARD_BG,
            elevation=1,
            size_hint_y=None,
            adaptive_height=True,
        )
        self.summary_label = MDLabel(
            text="0 transactions | Total: ₹0.00",
            font_style="Subtitle2",
            bold=True,
            adaptive_height=True,
        )
        export_card.add_widget(self.summary_label)

        exp_row = MDGridLayout(cols=3, spacing=dp(8), size_hint_y=None, height=dp(42))
        exp_row.add_widget(MDRaisedButton(text="Export CSV", on_release=lambda *_: self._export("csv")))
        exp_row.add_widget(MDRaisedButton(text="Export Excel", on_release=lambda *_: self._export("xlsx")))
        exp_row.add_widget(MDFlatButton(text="Export PDF", on_release=lambda *_: self._export("pdf")))
        export_card.add_widget(exp_row)

        family_row = MDGridLayout(cols=2, spacing=dp(8), size_hint_y=None, height=dp(42))
        family_row.add_widget(
            MDRaisedButton(
                text="Share Family Excel",
                on_release=lambda *_: self._share_family_excel(),
            )
        )
        family_row.add_widget(
            MDFlatButton(
                text="Import Family Excel",
                on_release=lambda *_: self._choose_family_excel(),
            )
        )
        export_card.add_widget(family_row)
        self.container.add_widget(export_card)

        self.tx_list_box = MDBoxLayout(
            orientation="vertical",
            spacing=dp(6),
            size_hint_y=None,
            adaptive_height=True,
        )
        self.container.add_widget(self.tx_list_box)

    def _open_category_filter(self) -> None:
        cats = ["All"] + [c.name for c in self.db.list_categories()]
        items = [
            {
                "text": c,
                "viewclass": "OneLineListItem",
                "on_release": lambda x=c: self._set_category_filter(x),
            }
            for c in cats
        ]
        self._cat_menu = MDDropdownMenu(caller=self.cat_filter_btn, items=items, width_mult=4)
        self._cat_menu.open()

    def _set_category_filter(self, cat: str) -> None:
        self._selected_category = cat
        self.cat_filter_btn.text = f"Category: {cat}"
        if self._cat_menu:
            self._cat_menu.dismiss()

    def _open_mode_filter(self) -> None:
        modes = ["All", *PAYMENT_MODES]
        items = [
            {
                "text": m,
                "viewclass": "OneLineListItem",
                "on_release": lambda x=m: self._set_mode_filter(x),
            }
            for m in modes
        ]
        self._mode_menu = MDDropdownMenu(caller=self.mode_filter_btn, items=items, width_mult=4)
        self._mode_menu.open()

    def _set_mode_filter(self, mode: str) -> None:
        self._selected_mode = mode
        self.mode_filter_btn.text = f"Mode: {mode}"
        if self._mode_menu:
            self._mode_menu.dismiss()

    def _reset_filters(self) -> None:
        self.start_date_field.text = ""
        self.end_date_field.text = ""
        self.search_field.text = ""
        self._selected_category = "All"
        self._selected_mode = "All"
        self.cat_filter_btn.text = "Category: All"
        self.mode_filter_btn.text = "Mode: All"
        self.refresh()

    def apply_month_filter(self, month: str, category: str | None = None) -> None:
        """Scope Reports tab strictly to `month` and optional `category`."""
        start_d, end_d = self.analytics.get_month_date_bounds(month)
        self.apply_date_range_filter(start_d, end_d, category=category)

    def apply_date_range_filter(
        self,
        start_date: str,
        end_date: str,
        category: str | None = None,
    ) -> None:
        """Scope Reports tab strictly to an inclusive date range and optional `category`."""
        self.start_date_field.text = start_date
        self.end_date_field.text = end_date
        self.search_field.text = ""
        self._selected_category = category or "All"
        self._selected_mode = "All"
        self.cat_filter_btn.text = f"Category: {self._selected_category}"
        self.mode_filter_btn.text = "Mode: All"
        self.refresh(render_chart=True, defer_chart=True)

    def mark_dirty(self) -> None:
        self._dirty = True
        self._last_chart_sig = None

    def refresh_if_needed(self, render_chart: bool = True) -> None:
        if self._dirty:
            self.refresh(render_chart=render_chart, defer_chart=True)
        elif render_chart and self._last_chart_sig is None:
            self._schedule_chart_render()

    def _switch_chart(self, kind: str) -> None:
        self._chart_kind = kind
        self._render_chart(force=True)

    def _schedule_chart_render(self) -> None:
        if self._chart_event is not None:
            self._chart_event.cancel()
        self._chart_event = Clock.schedule_once(lambda _dt: self._render_chart(), 0.04)

    def refresh(self, render_chart: bool = True, defer_chart: bool = False) -> None:
        self._dirty = False
        self._visible_limit = self.PAGE_SIZE
        tx_filter = TransactionFilter(
            start_date=self.start_date_field.text.strip() or None,
            end_date=self.end_date_field.text.strip() or None,
            category=self._selected_category,
            payment_mode=self._selected_mode,
            search_text=self.search_field.text.strip() or None,
        )
        self._filtered_txs = self.db.list_transactions(tx_filter)
        self._render_transaction_rows()

        if render_chart:
            if defer_chart:
                self._schedule_chart_render()
            else:
                self._render_chart()

    def _chart_signature(self) -> tuple:
        return (
            self._chart_kind,
            len(self._filtered_txs),
            tuple((t.id, t.category, t.amount, t.tx_date) for t in self._filtered_txs[:100]),
        )

    def _render_chart(self, force: bool = False) -> None:
        for k, btn in self.chart_btn_map.items():
            is_sel = k == self._chart_kind
            btn.md_bg_color = COLOR_PRIMARY if is_sel else (0.90, 0.92, 0.95, 1)
            btn.text_color = (1, 1, 1, 1) if is_sel else (0.15, 0.15, 0.18, 1)

        sig = self._chart_signature()
        if not force and sig == self._last_chart_sig and self._chart_path.exists():
            return

        try:
            if self._chart_kind == "pie":
                self.analytics.generate_category_pie_chart(self._filtered_txs, self._chart_path)
            elif self._chart_kind == "daily":
                self.analytics.generate_spending_trend_chart(
                    self._filtered_txs, self._chart_path, mode="daily"
                )
            elif self._chart_kind == "monthly":
                self.analytics.generate_spending_trend_chart(
                    self._filtered_txs, self._chart_path, mode="monthly"
                )
            else:
                self.analytics.generate_budget_vs_actual_chart(
                    self._chart_path, month=current_month_iso()
                )

            self.chart_image.source = ""
            self.chart_image.source = str(self._chart_path)
            self.chart_image.reload()
            self._last_chart_sig = sig
        except Exception as exc:
            self.summary_label.text += f" (Chart unavailable: {exc})"

    def _load_more_rows(self) -> None:
        self._visible_limit += self.PAGE_SIZE
        self._render_transaction_rows()

    def _render_transaction_rows(self) -> None:
        self.tx_list_box.clear_widgets()
        total = sum(tx.amount for tx in self._filtered_txs)
        total_count = len(self._filtered_txs)
        shown_count = min(total_count, self._visible_limit)
        if total_count > self.PAGE_SIZE:
            self.summary_label.text = (
                f"Showing {shown_count} of {total_count} transaction(s) | Total: {format_inr(total)}"
            )
        else:
            self.summary_label.text = (
                f"Showing {total_count} transaction(s) | Total: {format_inr(total)}"
            )

        if not self._filtered_txs:
            self.tx_list_box.add_widget(
                MDLabel(
                    text="No transactions match the current filters.",
                    theme_text_color="Secondary",
                    halign="center",
                    adaptive_height=True,
                )
            )
            return

        for tx in self._filtered_txs[: self._visible_limit]:
            self.tx_list_box.add_widget(self._build_tx_row(tx))

        remaining = total_count - self._visible_limit
        if remaining > 0:
            self.tx_list_box.add_widget(
                MDFlatButton(
                    text=f"Load More ({remaining} remaining)",
                    on_release=lambda *_: self._load_more_rows(),
                )
            )

    def _build_tx_row(self, tx: Transaction) -> MDCard:
        card = MDCard(
            orientation="horizontal",
            padding=dp(10),
            spacing=dp(8),
            radius=[dp(8)],
            md_bg_color=COLOR_CARD_BG,
            elevation=1,
            size_hint_y=None,
            adaptive_height=True,
        )
        left = MDBoxLayout(orientation="vertical", spacing=dp(2), size_hint_y=None, adaptive_height=True)
        title = tx.merchant or tx.category
        if tx.is_recurring:
            title += " [Recurring]"
        left.add_widget(MDLabel(text=title, font_style="Subtitle2", bold=True, adaptive_height=True))

        acct = f" (**{tx.account_last4})" if tx.account_last4 else ""
        tags = f" | #{', #'.join(tx.tags)}" if tx.tags else ""
        meta = f"{tx.tx_date} | {tx.category} | {tx.payment_mode}{acct}{tags}"
        left.add_widget(
            MDLabel(
                text=meta,
                font_style="Caption",
                theme_text_color="Secondary",
                adaptive_height=True,
            )
        )
        if tx.notes:
            left.add_widget(
                MDLabel(
                    text=tx.notes[:90],
                    font_style="Caption",
                    theme_text_color="Hint",
                    adaptive_height=True,
                )
            )

        right = MDBoxLayout(
            orientation="horizontal",
            spacing=dp(2),
            size_hint=(None, None),
            width=dp(185),
            height=dp(44),
        )
        right.add_widget(
            MDLabel(
                text=format_inr(tx.amount),
                font_style="Subtitle2",
                bold=True,
                halign="right",
            )
        )
        right.add_widget(
            MDIconButton(
                icon="pencil-outline",
                on_release=lambda _x, target_tx=tx: self._edit_tx_category(target_tx),
            )
        )
        right.add_widget(
            MDIconButton(
                icon="delete-outline",
                on_release=lambda _x, tid=tx.id, desc=title: self._confirm_delete(tid, desc),
            )
        )

        card.add_widget(left)
        card.add_widget(right)
        return card

    def _edit_tx_category(self, tx: Transaction) -> None:
        def _after_edit(_updated: Transaction) -> None:
            self.refresh()
            if self.on_data_changed:
                self.on_data_changed()

        show_category_picker_dialog(self.db, tx, on_updated=_after_edit)

    def _confirm_delete(self, tx_id: int | None, desc: str) -> None:
        if tx_id is None:
            return

        def _do_delete() -> None:
            self.db.delete_transaction(tx_id)
            self.refresh()
            if self.on_data_changed:
                self.on_data_changed()

        show_confirm_dialog(
            "Delete Transaction",
            f"Delete '{desc}' permanently?",
            on_confirm=_do_delete,
            confirm_text="Delete",
        )

    def _export(self, fmt: str) -> None:
        if not self._filtered_txs:
            show_info_dialog("Nothing to Export", "No transactions match the current filter.")
            return
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        out_dir = get_exports_dir()
        try:
            if fmt == "csv":
                dest = self.analytics.export_to_csv(
                    self._filtered_txs, out_dir / f"expenses_{stamp}.csv"
                )
            elif fmt == "xlsx":
                raw_dest = self.analytics.export_to_excel(
                    self._filtered_txs, out_dir / f"expenses_{stamp}.xlsx"
                )
                dest, _ = save_to_downloads(raw_dest)
            else:
                dest = self.analytics.export_to_pdf(
                    self._filtered_txs, out_dir / f"expenses_{stamp}.pdf"
                )
            show_info_dialog("Export Complete", f"Saved report to:\n{dest}")
        except Exception as exc:
            show_info_dialog("Export Failed", str(exc))

    def _share_family_excel(self) -> None:
        if not self._filtered_txs:
            show_info_dialog("Nothing to Share", "No transactions match the current filter.")
            return
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        out_dir = get_exports_dir()
        try:
            xlsx_path = self.analytics.export_to_excel(
                self._filtered_txs, out_dir / f"MyExpense_family_{stamp}.xlsx"
            )
            _ok, msg = share_file(
                xlsx_path,
                chooser_title="Share Family Expense Excel",
            )
            show_info_dialog("Family Excel Ready", msg)
        except Exception as exc:
            show_info_dialog("Share Failed", str(exc))

    def _choose_family_excel(self) -> None:
        show_file_chooser_dialog(
            title="Select Family Expense Excel (.xlsx)",
            filters=["*.xlsx"],
            on_select=self._import_family_excel,
        )

    def _import_family_excel(self, path: Path) -> None:
        try:
            result = self.analytics.import_from_excel(path, skip_duplicates=True)
            self.refresh()
            if self.on_data_changed:
                self.on_data_changed()
            show_info_dialog(
                "Family Excel Imported",
                f"Added: {result.added_count} expense(s) ({format_inr(result.total_amount_added)})\n"
                f"Skipped duplicates: {result.skipped_duplicates}\n"
                f"Skipped invalid rows: {result.skipped_invalid}",
            )
        except Exception as exc:
            show_info_dialog("Excel Import Failed", str(exc))
