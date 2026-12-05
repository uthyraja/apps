"""Tab 1: Dashboard & Budget Overview screen."""

from __future__ import annotations

from kivy.metrics import dp
from kivymd.uix.boxlayout import MDBoxLayout
from kivymd.uix.button import MDFlatButton, MDIconButton, MDRaisedButton
from kivymd.uix.card import MDCard
from kivymd.uix.gridlayout import MDGridLayout
from kivymd.uix.label import MDLabel
from kivymd.uix.progressbar import MDProgressBar
from kivymd.uix.scrollview import MDScrollView

from core.database import DatabaseRepository
from core.models import current_month_iso
from services.analytics import AnalyticsService, format_inr
from ui.widgets import (
    AlertBanner,
    BudgetProgressCard,
    COLOR_CARD_BG,
    status_rgba,
    trigger_android_sms_sync,
)


class DashboardTab(MDBoxLayout):
    """Displays Today's Spend, Monthly Budget Overview, Alerts, and Category Progress Bars."""

    def __init__(
        self,
        db: DatabaseRepository,
        analytics: AnalyticsService,
        on_quick_add=None,
        on_data_changed=None,
        **kwargs,
    ) -> None:
        super().__init__(orientation="vertical", padding=dp(12), spacing=dp(10), **kwargs)
        self.db = db
        self.analytics = analytics
        self.on_quick_add = on_quick_add
        self.on_data_changed = on_data_changed

        header = MDBoxLayout(orientation="horizontal", size_hint_y=None, height=dp(40), spacing=dp(6))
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

        action_bar = MDGridLayout(
            cols=2 if self.on_quick_add else 1,
            spacing=dp(8),
            size_hint_y=None,
            height=dp(42),
        )
        action_bar.add_widget(
            MDRaisedButton(
                text="Sync SMS (2 Mo)",
                on_release=lambda *_: trigger_android_sms_sync(
                    self.db,
                    on_synced=lambda _msg: self._after_sms_sync(),
                    months_back=2,
                ),
            )
        )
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

    def _after_sms_sync(self) -> None:
        self.refresh()
        if self.on_data_changed:
            self.on_data_changed()

    def refresh(self) -> None:
        """Reload budget calculations, alert banners, and category progress bars."""
        self.content.clear_widgets()
        month = current_month_iso()
        self.month_label.text = f"Budget Overview ({month})"

        today_spend = self.analytics.get_today_spend()
        month_spend = self.analytics.get_month_spend(month)
        overall, per_cat = self.analytics.get_budget_overview(month)
        alerts = self.analytics.get_active_alerts(month)

        # Quick summary cards: Today's Spend & This Month's Spend
        summary_grid = MDGridLayout(
            cols=2,
            spacing=dp(10),
            size_hint_y=None,
            height=dp(86),
        )
        summary_grid.add_widget(self._make_stat_card("Today's Spend", format_inr(today_spend)))
        summary_grid.add_widget(self._make_stat_card("This Month's Spend", format_inr(month_spend)))
        self.content.add_widget(summary_grid)

        # Overall Monthly Budget Card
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
        )
        top_line = MDBoxLayout(orientation="horizontal", size_hint_y=None, height=dp(26))
        top_line.add_widget(MDLabel(text="Total Monthly Budget", font_style="Subtitle1", bold=True))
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

        # Category Breakdown Progress Bars
        self.content.add_widget(
            MDLabel(
                text="Category Budgets (Green < 75% | Yellow 75-90% | Red > 90%)",
                font_style="Subtitle2",
                theme_text_color="Secondary",
                adaptive_height=True,
            )
        )
        for cat_status in per_cat:
            self.content.add_widget(BudgetProgressCard(cat_status))

    @staticmethod
    def _make_stat_card(title: str, value: str) -> MDCard:
        card = MDCard(
            orientation="vertical",
            padding=dp(12),
            spacing=dp(4),
            radius=[dp(10)],
            md_bg_color=COLOR_CARD_BG,
            elevation=1,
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
