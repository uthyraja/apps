"""Tab 1: Dashboard & Budget Overview screen."""

from __future__ import annotations

from datetime import date

from kivy.metrics import dp
from kivymd.uix.boxlayout import MDBoxLayout
from kivymd.uix.button import MDFlatButton, MDIconButton, MDRaisedButton
from kivymd.uix.card import MDCard
from kivymd.uix.dialog import MDDialog
from kivymd.uix.gridlayout import MDGridLayout
from kivymd.uix.label import MDLabel
from kivymd.uix.menu import MDDropdownMenu
from kivymd.uix.progressbar import MDProgressBar
from kivymd.uix.scrollview import MDScrollView
from kivymd.uix.textfield import MDTextField

from core.database import DatabaseRepository
from core.models import current_month_iso, today_iso
from core.security import validate_iso_date
from services.analytics import AnalyticsService, format_inr
from services.sms_parser import get_months_window_start, resolve_sms_sync_months
from ui.widgets import (
    AlertBanner,
    BudgetProgressCard,
    COLOR_CARD_BG,
    show_info_dialog,
    show_transaction_list_dialog,
    status_rgba,
    trigger_android_sms_sync,
)


class DashboardTab(MDBoxLayout):
    """Displays Today's Spend, Current-Month / Selected-Period Budget Overview, Alerts, and Category Bars."""

    def __init__(
        self,
        db: DatabaseRepository,
        analytics: AnalyticsService,
        on_quick_add=None,
        on_data_changed=None,
        on_open_category_reports=None,
        **kwargs,
    ) -> None:
        super().__init__(orientation="vertical", padding=dp(12), spacing=dp(8), **kwargs)
        self.db = db
        self.analytics = analytics
        self.on_quick_add = on_quick_add
        self.on_data_changed = on_data_changed
        self.on_open_category_reports = on_open_category_reports
        self._dirty = True
        self._period_mode = "current_month"  # current_month | last_month | last_2_months | custom
        self._custom_start = ""
        self._custom_end = ""
        self._period_menu: MDDropdownMenu | None = None

        header = MDBoxLayout(orientation="horizontal", size_hint_y=None, height=dp(38), spacing=dp(6))
        self.month_label = MDLabel(
            text=f"Budget Overview ({current_month_iso()})",
            font_style="H6",
            bold=True,
        )
        header.add_widget(self.month_label)
        header.add_widget(
            MDIconButton(
                icon="refresh",
                on_release=lambda *_: self.refresh(),
            )
        )
        self.add_widget(header)

        period_bar = MDBoxLayout(orientation="horizontal", size_hint_y=None, height=dp(36), spacing=dp(6))
        self.period_btn = MDFlatButton(
            text=self._period_button_label(),
            on_release=lambda *_: self._open_period_menu(),
        )
        period_bar.add_widget(self.period_btn)
        self.add_widget(period_bar)

        action_bar = MDGridLayout(
            cols=2 if self.on_quick_add else 1,
            spacing=dp(8),
            size_hint_y=None,
            height=dp(42),
        )
        self.sync_sms_btn = MDRaisedButton(
            text=self._sync_button_label(),
            on_release=lambda *_: trigger_android_sms_sync(
                self.db,
                on_synced=lambda _msg: self._after_sms_sync(),
                on_data_changed=self._after_sms_sync,
            ),
        )
        action_bar.add_widget(self.sync_sms_btn)
        if self.on_quick_add:
            action_bar.add_widget(
                MDFlatButton(
                    text="+ Add Expense",
                    on_release=lambda *_: self.on_quick_add(),
                )
            )
        self.add_widget(action_bar)

        self.scroll = MDScrollView()
        self.content = MDBoxLayout(
            orientation="vertical",
            spacing=dp(10),
            padding=(0, 0, 0, dp(16)),
            size_hint_y=None,
            adaptive_height=True,
        )
        self.scroll.add_widget(self.content)
        self.add_widget(self.scroll)

        self.refresh()

    @staticmethod
    def _previous_month_iso(ref_date: date | None = None) -> str:
        ref = ref_date or date.today()
        if ref.month == 1:
            return f"{ref.year - 1:04d}-12"
        return f"{ref.year:04d}-{ref.month - 1:02d}"

    def _active_period_bounds(self) -> tuple[str, str, str, bool]:
        """Return (start_date, end_date, short_label, is_single_month)."""
        if self._period_mode == "last_month":
            prev_m = self._previous_month_iso()
            start_d, end_d = self.analytics.get_month_date_bounds(prev_m)
            return start_d, end_d, prev_m, True
        if self._period_mode == "last_2_months":
            start_d = get_months_window_start(2).isoformat()
            end_d = today_iso()
            return start_d, end_d, f"{start_d} to {end_d}", False
        if self._period_mode == "custom" and self._custom_start and self._custom_end:
            return (
                self._custom_start,
                self._custom_end,
                f"{self._custom_start} to {self._custom_end}",
                False,
            )
        cur_m = current_month_iso()
        start_d, end_d = self.analytics.get_month_date_bounds(cur_m)
        return start_d, end_d, cur_m, True

    def _period_button_label(self) -> str:
        if self._period_mode == "last_month":
            return f"Period: Last Month ({self._previous_month_iso()}) ▾"
        if self._period_mode == "last_2_months":
            return "Period: Last 2 Months ▾"
        if self._period_mode == "custom" and self._custom_start and self._custom_end:
            return f"Period: {self._custom_start} to {self._custom_end} ▾"
        return f"Period: Current Month ({current_month_iso()}) ▾"

    def _open_period_menu(self) -> None:
        cur_m = current_month_iso()
        prev_m = self._previous_month_iso()
        options = [
            (f"Current Month ({cur_m})", "current_month"),
            (f"Last Month ({prev_m})", "last_month"),
            ("Last 2 Months", "last_2_months"),
            ("Custom Period...", "custom"),
        ]
        items = [
            {
                "text": label,
                "viewclass": "OneLineListItem",
                "on_release": lambda mode=key: self._select_period_mode(mode),
            }
            for label, key in options
        ]
        self._period_menu = MDDropdownMenu(caller=self.period_btn, items=items, width_mult=4)
        self._period_menu.open()

    def _select_period_mode(self, mode: str) -> None:
        if self._period_menu:
            self._period_menu.dismiss()
        if mode == "custom":
            self._open_custom_period_dialog()
            return
        self._period_mode = mode
        self.refresh()

    def _open_custom_period_dialog(self) -> None:
        cur_start, cur_end = self.analytics.get_month_date_bounds(current_month_iso())
        start_val = self._custom_start or cur_start
        end_val = self._custom_end or today_iso() or cur_end

        box = MDBoxLayout(
            orientation="vertical",
            spacing=dp(8),
            size_hint_y=None,
            height=dp(128),
        )
        start_field = MDTextField(
            hint_text="Start Date (YYYY-MM-DD)",
            text=start_val,
            mode="rectangle",
        )
        end_field = MDTextField(
            hint_text="End Date (YYYY-MM-DD)",
            text=end_val,
            mode="rectangle",
        )
        box.add_widget(start_field)
        box.add_widget(end_field)

        dialog: MDDialog | None = None

        def _cancel(*_args) -> None:
            if dialog:
                dialog.dismiss()

        def _apply(*_args) -> None:
            try:
                s = validate_iso_date(start_field.text.strip())
                e = validate_iso_date(end_field.text.strip())
                if date.fromisoformat(e) < date.fromisoformat(s):
                    raise ValueError("End date must be on or after start date.")
            except ValueError as exc:
                show_info_dialog("Invalid Period", str(exc))
                return
            self._custom_start = s
            self._custom_end = e
            self._period_mode = "custom"
            if dialog:
                dialog.dismiss()
            self.refresh()

        dialog = MDDialog(
            title="Select Dashboard Period",
            type="custom",
            content_cls=box,
            buttons=[
                MDFlatButton(text="Cancel", on_release=_cancel),
                MDRaisedButton(text="Apply", on_release=_apply),
            ],
        )
        dialog.open()

    def _sync_button_label(self) -> str:
        months = resolve_sms_sync_months(self.db)
        return "Sync SMS (2 Mo)" if months >= 2 else "Sync SMS (1 Mo)"

    def mark_dirty(self) -> None:
        self._dirty = True

    def refresh_if_needed(self) -> None:
        if self._dirty:
            self.refresh()

    def _after_sms_sync(self) -> None:
        self.refresh()
        if self.on_data_changed:
            self.on_data_changed()

    def _open_today_expenses(self) -> None:
        today = today_iso()
        txs = self.analytics.get_period_transactions(today, today)
        show_transaction_list_dialog(
            self.db,
            title=f"Today's Expenses ({today})",
            transactions=txs,
            empty_message="No expenses recorded for today.",
            on_data_changed=self._after_sms_sync,
            reload_transactions=lambda: self.analytics.get_period_transactions(today, today),
        )

    def _open_period_expenses(self, category: str | None = None) -> None:
        start_d, end_d, period_label, _is_month = self._active_period_bounds()
        txs = self.analytics.get_period_transactions(start_d, end_d, category=category)
        title = f"{category} ({period_label})" if category else f"All Expenses ({period_label})"
        empty_msg = (
            f"No {category} expenses recorded for {period_label}."
            if category
            else f"No expenses recorded for {period_label}."
        )
        footer_action = (
            (
                "View in Reports",
                lambda s=start_d, e=end_d, c=category: self.on_open_category_reports(s, e, c),
            )
            if self.on_open_category_reports
            else None
        )
        show_transaction_list_dialog(
            self.db,
            title=title,
            transactions=txs,
            empty_message=empty_msg,
            on_data_changed=self._after_sms_sync,
            reload_transactions=lambda s=start_d, e=end_d, c=category: self.analytics.get_period_transactions(
                s, e, category=c
            ),
            footer_action=footer_action,
        )

    def refresh(self) -> None:
        """Reload budget calculations, alert banners, and category progress bars for selected period."""
        self._dirty = False
        self.content.clear_widgets()
        start_d, end_d, period_label, is_single_month = self._active_period_bounds()
        self.month_label.text = f"Budget Overview ({period_label})" if is_single_month else "Period Overview"
        self.period_btn.text = self._period_button_label()
        self.sync_sms_btn.text = self._sync_button_label()

        today_spend = self.analytics.get_today_spend()
        if is_single_month:
            target_month = period_label
            overall, per_cat = self.analytics.get_budget_overview(target_month)
        else:
            overall, per_cat = self.analytics.get_period_overview(start_d, end_d)
        period_spend = overall.spent_amount
        alerts = self.analytics.get_active_alerts(overview=(overall, per_cat))

        # Quick summary cards: Today's Spend & Selected Period Spend
        summary_grid = MDGridLayout(
            cols=2,
            spacing=dp(10),
            size_hint_y=None,
            height=dp(86),
        )
        summary_grid.add_widget(
            self._make_stat_card(
                "Today's Spend ›",
                format_inr(today_spend),
                on_release=lambda *_: self._open_today_expenses(),
            )
        )
        period_card_title = "This Month's Spend ›" if self._period_mode == "current_month" else "Period Spend ›"
        summary_grid.add_widget(
            self._make_stat_card(
                period_card_title,
                format_inr(period_spend),
                on_release=lambda *_: self._open_period_expenses(category=None),
            )
        )
        self.content.add_widget(summary_grid)

        # Overall Budget Card for current month / selected period
        overall_rgba = status_rgba(overall.status_color)
        overall_card = MDCard(
            orientation="vertical",
            padding=dp(14),
            spacing=dp(8),
            radius=[dp(12)],
            md_bg_color=COLOR_CARD_BG,
            elevation=2,
            size_hint_y=None,
            adaptive_height=True,
            on_release=lambda *_: self._open_period_expenses(category=None),
        )
        top_line = MDBoxLayout(orientation="horizontal", size_hint_y=None, height=dp(26))
        budget_heading = "Total Monthly Budget ›" if is_single_month else f"{overall.category} ›"
        top_line.add_widget(MDLabel(text=budget_heading, font_style="Subtitle1", bold=True))
        top_line.add_widget(
            MDLabel(
                text=f"{overall.percentage:.1f}% used",
                theme_text_color="Custom",
                text_color=overall_rgba,
                bold=True,
                halign="right",
                size_hint_x=0.4,
            )
        )
        overall_card.add_widget(top_line)
        overall_card.add_widget(
            MDProgressBar(
                value=min(max(overall.percentage, 0.0), 100.0),
                color=overall_rgba,
                size_hint_y=None,
                height=dp(10),
            )
        )

        metrics_grid = MDGridLayout(cols=3, spacing=dp(8), size_hint_y=None, height=dp(44))
        metrics_grid.add_widget(self._mini_metric("Budget", format_inr(overall.limit_amount)))
        metrics_grid.add_widget(self._mini_metric("Spent", format_inr(overall.spent_amount)))
        rem_title = "Remaining" if overall.remaining_amount >= 0 else "Overspent"
        metrics_grid.add_widget(
            self._mini_metric(
                rem_title,
                format_inr(abs(overall.remaining_amount)),
                color=overall_rgba,
            )
        )
        overall_card.add_widget(metrics_grid)
        self.content.add_widget(overall_card)

        # Active Budget Alerts (80% / 100%)
        if alerts:
            self.content.add_widget(
                MDLabel(
                    text="Budget Alerts",
                    font_style="Subtitle1",
                    bold=True,
                    adaptive_height=True,
                )
            )
            for alert in alerts:
                self.content.add_widget(AlertBanner(alert["level"], alert["message"]))

        # Category Breakdown Progress Bars (clickable for selected period drill-down)
        scope_text = "current month" if self._period_mode == "current_month" else period_label
        self.content.add_widget(
            MDLabel(
                text=f"Category Budgets — Tap any category for {scope_text}",
                font_style="Subtitle2",
                theme_text_color="Secondary",
                adaptive_height=True,
            )
        )
        for cat_status in per_cat:
            self.content.add_widget(
                BudgetProgressCard(
                    cat_status,
                    on_release=lambda _x, cname=cat_status.category: self._open_period_expenses(
                        category=cname
                    ),
                )
            )

    @staticmethod
    def _make_stat_card(title: str, value: str, on_release=None) -> MDCard:
        kwargs = {}
        if on_release is not None:
            kwargs["on_release"] = on_release
        card = MDCard(
            orientation="vertical",
            padding=dp(12),
            spacing=dp(4),
            radius=[dp(10)],
            md_bg_color=COLOR_CARD_BG,
            elevation=1,
            **kwargs,
        )
        card.add_widget(MDLabel(text=title, font_style="Caption", theme_text_color="Secondary"))
        card.add_widget(MDLabel(text=value, font_style="H6", bold=True))
        return card

    @staticmethod
    def _mini_metric(label: str, value: str, color=None) -> MDBoxLayout:
        box = MDBoxLayout(orientation="vertical")
        box.add_widget(MDLabel(text=label, font_style="Caption", theme_text_color="Secondary"))
        lbl = MDLabel(text=value, font_style="Body2", bold=True)
        if color:
            lbl.theme_text_color = "Custom"
            lbl.text_color = color
        box.add_widget(lbl)
        return box
