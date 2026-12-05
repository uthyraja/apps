"""Reusable KivyMD widgets, color themes, dialogs, and file chooser helpers."""

from __future__ import annotations

from pathlib import Path
from typing import Callable

from kivy.clock import Clock
from kivy.metrics import dp
from kivy.uix.boxlayout import BoxLayout
from kivy.uix.filechooser import FileChooserListView
from kivymd.uix.boxlayout import MDBoxLayout
from kivymd.uix.button import MDFlatButton, MDRaisedButton
from kivymd.uix.card import MDCard
from kivymd.uix.dialog import MDDialog
from kivymd.uix.label import MDLabel
from kivymd.uix.progressbar import MDProgressBar

from core.models import BudgetStatus
from services.analytics import format_inr


COLOR_GREEN = (0.18, 0.65, 0.28, 1)
COLOR_YELLOW = (0.95, 0.62, 0.05, 1)
COLOR_RED = (0.85, 0.18, 0.18, 1)
COLOR_PRIMARY = (0.12, 0.53, 0.90, 1)
COLOR_CARD_BG = (0.98, 0.98, 0.99, 1)
COLOR_ALERT_WARN_BG = (1.0, 0.95, 0.82, 1)
COLOR_ALERT_CRIT_BG = (1.0, 0.89, 0.89, 1)


def status_rgba(status_color: str) -> tuple[float, float, float, float]:
    if status_color == "red":
        return COLOR_RED
    if status_color == "yellow":
        return COLOR_YELLOW
    return COLOR_GREEN


def show_info_dialog(title: str, text: str) -> MDDialog:
    """Display a modal information dialog."""
    dialog: MDDialog | None = None

    def _close(*_args) -> None:
        if dialog:
            dialog.dismiss()

    dialog = MDDialog(
        title=title,
        text=text,
        buttons=[MDRaisedButton(text="OK", on_release=_close)],
    )
    dialog.open()
    return dialog


def show_confirm_dialog(
    title: str,
    text: str,
    on_confirm: Callable[[], None],
    confirm_text: str = "Confirm",
    cancel_text: str = "Cancel",
) -> MDDialog:
    """Display a modal confirmation dialog."""
    dialog: MDDialog | None = None

    def _cancel(*_args) -> None:
        if dialog:
            dialog.dismiss()

    def _confirm(*_args) -> None:
        if dialog:
            dialog.dismiss()
        on_confirm()

    dialog = MDDialog(
        title=title,
        text=text,
        buttons=[
            MDFlatButton(text=cancel_text, on_release=_cancel),
            MDRaisedButton(text=confirm_text, on_release=_confirm),
        ],
    )
    dialog.open()
    return dialog


def show_file_chooser_dialog(
    title: str,
    filters: list[str],
    on_select: Callable[[Path], None],
    start_path: str | Path | None = None,
) -> MDDialog:
    """Display a cross-platform Kivy FileChooser dialog."""
    root = BoxLayout(orientation="vertical", size_hint_y=None, height=dp(360), spacing=dp(8))
    chooser = FileChooserListView(
        path=str(start_path or Path.home()),
        filters=filters,
        dirselect=False,
    )
    root.add_widget(chooser)
    dialog: MDDialog | None = None

    def _cancel(*_args) -> None:
        if dialog:
            dialog.dismiss()

    def _choose(*_args) -> None:
        if chooser.selection:
            selected = Path(chooser.selection[0])
            if dialog:
                dialog.dismiss()
            on_select(selected)

    dialog = MDDialog(
        title=title,
        type="custom",
        content_cls=root,
        buttons=[
            MDFlatButton(text="Cancel", on_release=_cancel),
            MDRaisedButton(text="Select", on_release=_choose),
        ],
    )
    dialog.open()
    return dialog


def trigger_android_sms_sync(
    db,
    on_synced: Callable[[str], None] | None = None,
    months_back: int = 2,
) -> None:
    """Sync last `months_back` calendar months of bank/UPI SMS on Android with permission prompt."""
    from core.platform_bridge import (
        has_android_permission,
        is_android,
        request_android_permissions,
    )
    from services.sms_parser import sync_android_sms_for_months

    if not is_android():
        show_info_dialog(
            "Desktop Mode",
            "Direct Android SMS inbox sync (`android.provider.Telephony.Sms`) runs on Android APK builds. "
            "On Desktop, use Add -> SMS Parse to paste SMS alerts or import a CSV/TXT file.",
        )
        return

    def _run_sync() -> None:
        try:
            scanned, added, skipped = sync_android_sms_for_months(
                db, months_back=months_back, limit=300
            )
            msg = (
                f"Scanned {scanned} transaction SMS from the last {months_back} months:\n"
                f"• Added: {added} new expense(s)\n"
                f"• Skipped duplicates: {skipped}"
            )
            if on_synced:
                on_synced(msg)
            show_info_dialog("2-Month SMS Sync Complete", msg)
        except Exception as exc:
            show_info_dialog("Android SMS Sync", str(exc))

    if not has_android_permission("android.permission.READ_SMS"):
        def _on_perm(_perms, grants) -> None:
            if grants and all(grants):
                Clock.schedule_once(lambda _dt: _run_sync(), 0.1)
            else:
                Clock.schedule_once(
                    lambda _dt: show_info_dialog(
                        "SMS Permission Needed",
                        "SMS permission was not granted. On sideloaded APKs (Android 13+), open "
                        "Phone Settings -> Apps -> MyExpense -> 3-dots menu -> Allow restricted settings, "
                        "then grant SMS permission.",
                    ),
                    0.1,
                )

        request_android_permissions(["android.permission.READ_SMS"], callback=_on_perm)
        return

    _run_sync()


class AlertBanner(MDCard):
    """Colored in-app budget alert banner."""

    def __init__(self, level: str, message: str, **kwargs) -> None:
        bg = COLOR_ALERT_CRIT_BG if level == "critical" else COLOR_ALERT_WARN_BG
        text_col = COLOR_RED if level == "critical" else (0.55, 0.35, 0.0, 1)
        prefix = "BUDGET EXCEEDED" if level == "critical" else "BUDGET WARNING"
        super().__init__(
            orientation="vertical",
            padding=dp(10),
            radius=[dp(8)],
            md_bg_color=bg,
            size_hint_y=None,
            adaptive_height=True,
            **kwargs,
        )
        self.add_widget(
            MDLabel(
                text=f"{prefix}: {message}",
                theme_text_color="Custom",
                text_color=text_col,
                font_style="Body2",
                bold=True,
                adaptive_height=True,
            )
        )


class BudgetProgressCard(MDCard):
    """Card displaying a category's budget limit, spend, remaining balance, and progress bar."""

    def __init__(self, status: BudgetStatus, **kwargs) -> None:
        super().__init__(
            orientation="vertical",
            padding=dp(12),
            spacing=dp(6),
            radius=[dp(10)],
            md_bg_color=COLOR_CARD_BG,
            elevation=1,
            size_hint_y=None,
            adaptive_height=True,
            **kwargs,
        )
        rgba = status_rgba(status.status_color)

        top_row = MDBoxLayout(orientation="horizontal", size_hint_y=None, height=dp(24))
        top_row.add_widget(
            MDLabel(
                text=status.category,
                font_style="Subtitle1",
                bold=True,
                halign="left",
            )
        )
        top_row.add_widget(
            MDLabel(
                text=f"{status.percentage:.1f}%",
                theme_text_color="Custom",
                text_color=rgba,
                font_style="Subtitle2",
                bold=True,
                halign="right",
                size_hint_x=0.35,
            )
        )
        self.add_widget(top_row)

        bar = MDProgressBar(
            value=min(max(status.percentage, 0.0), 100.0),
            color=rgba,
            size_hint_y=None,
            height=dp(8),
        )
        self.add_widget(bar)

        rem_label = (
            f"Remaining: {format_inr(status.remaining_amount)}"
            if status.remaining_amount >= 0
            else f"Over by: {format_inr(abs(status.remaining_amount))}"
        )
        bottom_row = MDBoxLayout(orientation="horizontal", size_hint_y=None, height=dp(20))
        bottom_row.add_widget(
            MDLabel(
                text=f"Spent: {format_inr(status.spent_amount)} / {format_inr(status.limit_amount)}",
                font_style="Caption",
                theme_text_color="Secondary",
            )
        )
        bottom_row.add_widget(
            MDLabel(
                text=rem_label,
                font_style="Caption",
                theme_text_color="Custom",
                text_color=rgba,
                halign="right",
                size_hint_x=0.45,
            )
        )
        self.add_widget(bottom_row)
